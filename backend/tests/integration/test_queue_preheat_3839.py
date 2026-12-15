"""A queue job's preheat over HTTP and through the dispatch (upstream #3839, G02 N10).

Start now has the rights of starting a job and answers 409 when the job is not heating; the printer's REST
status carries the stage the push carries; the dispatch hands the stage its job and owner, and the print's
archive keeps the note of a wait that ran out (m311), which the archive API reads back.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text, update

from backend.app.core import database
from backend.app.core.permissions import Permission
from backend.app.migrations import m311_archive_preheat_note as migration
from backend.app.models.archive import PrintArchive
from backend.app.models.print_queue import PrintQueueItem
from backend.app.services import preheat
from backend.app.services.printer_manager import printer_manager
from backend.tests.integration.test_dispatch_attempt_outcome import a_queued_job
from backend.tests.integration.test_dispatch_without_original import clean_spool_state, sessions  # noqa: F401
from backend.tests.integration.test_workshop_library_rights import _jwt, _user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

QUEUE_OWN = [Permission.QUEUE_READ_OWN.value, Permission.QUEUE_UPDATE_OWN.value]
NOTE = {"kind": "max_wait", "waited_seconds": 900, "bed": 60.0, "bed_target": 60, "chamber": 41.0, "chamber_target": 45}


@pytest.fixture(autouse=True)
def _no_stage_left():
    yield
    preheat._heating.clear()
    preheat._start_now.clear()
    printer_manager._queue_preheat.clear()


async def _job(db_session, tmp_path, printer_factory, monkeypatch, *, status="printing", owner=None):
    printer_id, _queue_id, _mqtt, item_id = await a_queued_job(
        db_session, tmp_path, printer_factory, monkeypatch, "library"
    )
    async with database.async_session() as db:
        await db.execute(
            update(PrintQueueItem)
            .where(PrintQueueItem.id == item_id)
            .values(status=status, created_by_id=owner.id if owner else None)
        )
        await db.commit()
    return printer_id, item_id


def _heating(printer_id: int, item_id: int) -> None:
    """The stage running for this job, as ``preheat_and_soak`` registers it."""
    preheat._heating[item_id] = printer_id


class TestStartNow:
    async def test_ends_the_stage_of_a_heating_job(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        printer_id, item_id = await _job(db_session, tmp_path, printer_factory, monkeypatch)
        _heating(printer_id, item_id)

        response = await committing_client.post(f"/api/v1/queue/{item_id}/start-now")

        assert response.status_code == 200, response.text
        assert item_id in preheat._start_now

    @pytest.mark.parametrize("status", ["pending", "printing"])
    async def test_a_job_not_heating_is_409(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch, status
    ):
        """Pending has not started; printing here is the upload or the print itself, no stage running."""
        _printer_id, item_id = await _job(db_session, tmp_path, printer_factory, monkeypatch, status=status)

        response = await committing_client.post(f"/api/v1/queue/{item_id}/start-now")

        assert response.status_code == 409
        assert not preheat._start_now

    async def test_a_heating_job_no_longer_printing_is_409(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        printer_id, item_id = await _job(db_session, tmp_path, printer_factory, monkeypatch, status="cancelled")
        _heating(printer_id, item_id)

        assert (await committing_client.post(f"/api/v1/queue/{item_id}/start-now")).status_code == 409
        assert not preheat._start_now

    async def test_a_missing_job_is_404(self, committing_client, db_session):
        assert (await committing_client.post("/api/v1/queue/987654/start-now")).status_code == 404

    async def test_an_own_only_holder_starts_only_their_own(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        mine = await _user(db_session, "pre_mine", QUEUE_OWN)
        theirs = await _user(db_session, "pre_theirs", QUEUE_OWN)
        printer_id, item_id = await _job(db_session, tmp_path, printer_factory, monkeypatch, owner=theirs)
        _heating(printer_id, item_id)
        headers = await _jwt(mine.username)

        assert (await committing_client.post(f"/api/v1/queue/{item_id}/start-now", headers=headers)).status_code == 403
        assert not preheat._start_now

        async with database.async_session() as db:
            await db.execute(update(PrintQueueItem).where(PrintQueueItem.id == item_id).values(created_by_id=mine.id))
            await db.commit()
        assert (await committing_client.post(f"/api/v1/queue/{item_id}/start-now", headers=headers)).status_code == 200

    async def test_needs_the_right_to_change_the_queue(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        reader = await _user(db_session, "pre_reader", [Permission.QUEUE_READ_ALL.value])
        printer_id, item_id = await _job(db_session, tmp_path, printer_factory, monkeypatch)
        _heating(printer_id, item_id)

        response = await committing_client.post(
            f"/api/v1/queue/{item_id}/start-now", headers=await _jwt(reader.username)
        )

        assert response.status_code == 403
        assert not preheat._start_now


class TestThePrinterStatus:
    async def test_carries_the_stage_and_none_outside_it(self, committing_client, printer_factory):
        printer = await printer_factory()
        url = f"/api/v1/printers/{printer.id}/status"
        assert (await committing_client.get(url)).json()["queue_preheat"] is None

        printer_manager._queue_preheat[printer.id] = {
            "queue_item_id": 3,
            "created_by_id": None,
            "stage": "soak",
            "bed_target": 60,
            "chamber_target": 45,
            "chamber_measured": True,
            "started_at": "2026-12-14T09:00:00+00:00",
            "wait_ends_at": "2026-12-14T09:15:00+00:00",
            "soak_seconds": 300,
            "soak_ends_at": "2026-12-14T09:10:00+00:00",
            "timed_out": False,
            "bed_reached": None,
            "chamber_reached": None,
        }
        shown = (await committing_client.get(url)).json()["queue_preheat"]

        assert shown["stage"] == "soak" and shown["queue_item_id"] == 3 and shown["soak_seconds"] == 300


class TestTheNote:
    @pytest.mark.parametrize("kind", ["library", "archive"])
    @pytest.mark.parametrize("note", [NOTE, None], ids=["ran-out", "reached"])
    async def test_the_dispatch_keeps_it_on_the_prints_archive(
        self, db_session, test_engine, tmp_path, printer_factory, monkeypatch, sessions, kind, note
    ):
        from backend.app.services.background_dispatch import RESPONSE_ACCEPTED
        from backend.tests.integration.test_dispatch_attempt_verdicts import a_job_and_its_dispatch, one_tick

        _queue_id, mqtt, item_id, service, scheduler, spawned = await a_job_and_its_dispatch(
            db_session, test_engine, tmp_path, printer_factory, monkeypatch, kind
        )
        monkeypatch.setattr(service, "_await_print_response", AsyncMock(return_value=RESPONSE_ACCEPTED))
        asked = []

        async def stage(_db, _printer, archive, **kwargs):
            asked.append((archive.id, kwargs))
            return note

        monkeypatch.setattr(preheat, "preheat_and_soak", stage)

        await one_tick(scheduler, spawned)

        mqtt._client.publish.assert_called_once()
        [(archive_id, kwargs)] = asked
        async with database.async_session() as db:
            item = await db.get(PrintQueueItem, item_id)
            archive = await db.get(PrintArchive, archive_id)
        assert (kwargs["queue_item_id"], kwargs["owner_id"]) == (item_id, item.created_by_id)
        assert (json.loads(archive.preheat_note) if archive.preheat_note else None) == note

    async def test_the_archive_api_reads_it_back(self, committing_client, db_session, tmp_path):
        archive = PrintArchive(
            filename="lamp.gcode.3mf",
            file_path="",
            file_size=0,
            status="completed",
            source_content_hash="a" * 64,
            preheat_note=json.dumps(NOTE),
        )
        plain = PrintArchive(
            filename="cup.gcode.3mf", file_path="", file_size=0, status="completed", source_content_hash="b" * 64
        )
        db_session.add_all([archive, plain])
        await db_session.commit()

        assert (await committing_client.get(f"/api/v1/archives/{archive.id}")).json()["preheat_note"] == NOTE
        assert (await committing_client.get(f"/api/v1/archives/{plain.id}")).json()["preheat_note"] is None


async def test_m311_adds_the_column_once(test_engine):
    async with test_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE print_archives DROP COLUMN preheat_note"))
    async with test_engine.begin() as conn:
        await migration.upgrade(conn)
        await migration.upgrade(conn)  # a rerun adds nothing
        await conn.execute(text("SELECT preheat_note FROM print_archives"))

    assert migration.version == 311
