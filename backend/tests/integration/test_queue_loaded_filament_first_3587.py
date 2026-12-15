"""«Loaded filament first» over HTTP (upstream #3587 / #3659, G02 N12).

«Print anyway» has the rights of ``/start`` (an ownerless job becomes the presser's) and only prints past a short
spool; the two settings round-trip, a
null limit included; m312 adds the column and renames only the untouched template.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text, update

from backend.app.core import database
from backend.app.core.permissions import Permission
from backend.app.migrations import m312_queue_filament_first as migration
from backend.app.models.print_queue import PrintQueueItem
from backend.tests.integration.test_dispatch_attempt_outcome import a_queued_job
from backend.tests.integration.test_dispatch_without_original import clean_spool_state, sessions  # noqa: F401
from backend.tests.integration.test_workshop_library_rights import _jwt, _user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


class TestPrintAnyway:
    async def _job(self, db_session, tmp_path, printer_factory, monkeypatch, *, code="filament_short", owner=None):
        _printer_id, _queue_id, _mqtt, item_id = await a_queued_job(
            db_session, tmp_path, printer_factory, monkeypatch, "library"
        )
        async with database.async_session() as db:
            await db.execute(
                update(PrintQueueItem)
                .where(PrintQueueItem.id == item_id)
                .values(
                    status="pending",
                    waiting_reason="Waiting for filament: PLA in A2 (12 g left, needs 40 g)",
                    waiting_reason_code=code,
                    created_by_id=owner.id if owner else None,
                )
            )
            await db.commit()
        return item_id

    async def test_marks_the_row_and_clears_its_wait(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        item_id = await self._job(db_session, tmp_path, printer_factory, monkeypatch)

        response = await committing_client.post(f"/api/v1/queue/{item_id}/print-anyway")

        assert response.status_code == 200, response.text
        async with database.async_session() as db:
            row = await db.get(PrintQueueItem, item_id)
            assert (row.skip_filament_check, row.waiting_reason, row.waiting_reason_code) == (True, None, None)
        listed = await committing_client.get(f"/api/v1/queue/{item_id}")
        assert listed.json()["skip_filament_check"] is True

    @pytest.mark.parametrize("code", ["filament_wait", None])
    async def test_only_a_short_spool_is_printed_past(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch, code
    ):
        item_id = await self._job(db_session, tmp_path, printer_factory, monkeypatch, code=code)

        response = await committing_client.post(f"/api/v1/queue/{item_id}/print-anyway")

        assert response.status_code == 409
        async with database.async_session() as db:
            assert (await db.get(PrintQueueItem, item_id)).skip_filament_check is False

    async def test_a_missing_job_is_404(self, committing_client, db_session):
        assert (await committing_client.post("/api/v1/queue/987654/print-anyway")).status_code == 404

    async def test_an_own_only_holder_prints_only_their_own(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        own = [Permission.QUEUE_READ_OWN.value, Permission.QUEUE_UPDATE_OWN.value]
        mine = await _user(db_session, "pa_mine", own)
        theirs = await _user(db_session, "pa_theirs", own)
        item_id = await self._job(db_session, tmp_path, printer_factory, monkeypatch, owner=theirs)
        headers = await _jwt(mine.username)

        assert (
            await committing_client.post(f"/api/v1/queue/{item_id}/print-anyway", headers=headers)
        ).status_code == 403
        async with database.async_session() as db:
            await db.execute(update(PrintQueueItem).where(PrintQueueItem.id == item_id).values(created_by_id=mine.id))
            await db.commit()
        assert (
            await committing_client.post(f"/api/v1/queue/{item_id}/print-anyway", headers=headers)
        ).status_code == 200

    async def test_an_own_only_holder_takes_an_ownerless_job_as_start_does(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        """Review r1 m2: an ownerless job (a VP upload) is the _OWN holder's to start, as ``/start`` lets them --
        upstream's «Print anyway» is ``/start`` -- and it becomes theirs."""
        mine = await _user(db_session, "pa_claim", [Permission.QUEUE_READ_OWN.value, Permission.QUEUE_UPDATE_OWN.value])
        item_id = await self._job(db_session, tmp_path, printer_factory, monkeypatch)

        response = await committing_client.post(
            f"/api/v1/queue/{item_id}/print-anyway", headers=await _jwt(mine.username)
        )

        assert response.status_code == 200, response.text
        async with database.async_session() as db:
            row = await db.get(PrintQueueItem, item_id)
            assert (row.skip_filament_check, row.created_by_id) == (True, mine.id)

    async def test_needs_the_right_to_change_the_queue(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        reader = await _user(db_session, "pa_reader", [Permission.QUEUE_READ_ALL.value])
        item_id = await self._job(db_session, tmp_path, printer_factory, monkeypatch)

        response = await committing_client.post(
            f"/api/v1/queue/{item_id}/print-anyway", headers=await _jwt(reader.username)
        )

        assert response.status_code == 403


class TestTheSettings:
    async def test_defaults_and_a_null_limit_round_trip(self, committing_client):
        settings = (await committing_client.get("/api/v1/settings/")).json()
        assert (settings["queue_loaded_filament_first"], settings["queue_max_wait_hours"]) == (False, 48)

        saved = await committing_client.put(
            "/api/v1/settings/", json={"queue_loaded_filament_first": True, "queue_max_wait_hours": None}
        )
        assert saved.status_code == 200, saved.text
        settings = (await committing_client.get("/api/v1/settings/")).json()
        assert (settings["queue_loaded_filament_first"], settings["queue_max_wait_hours"]) == (True, None)

        await committing_client.put("/api/v1/settings/", json={"queue_max_wait_hours": 12})
        assert (await committing_client.get("/api/v1/settings/")).json()["queue_max_wait_hours"] == 12

    async def test_a_limit_out_of_range_is_refused(self, committing_client):
        response = await committing_client.put("/api/v1/settings/", json={"queue_max_wait_hours": 0})
        assert response.status_code == 422


async def test_m312_adds_the_column_once_and_renames_only_the_untouched_template(test_engine):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    async with test_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE print_queue DROP COLUMN skip_filament_check"))
        await conn.execute(text("DELETE FROM notification_templates WHERE event_type = 'queue_job_waiting'"))
        await conn.execute(
            text(
                "INSERT INTO notification_templates (event_type, name, title_template, body_template, is_default) "
                "VALUES ('queue_job_waiting', 'Авточерга потребує уваги', 'My own title', 'b', 1)"
            )
        )
    async with test_engine.begin() as conn:
        await migration.upgrade(conn)
        await migration.upgrade(conn)  # a rerun adds nothing
        await conn.execute(text("SELECT skip_filament_check FROM print_queue"))
    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    await migration.seed(factory)
    await migration.seed(factory)

    async with test_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT name, title_template FROM notification_templates WHERE event_type = 'queue_job_waiting'")
            )
        ).one()
    assert tuple(row) == ("Черга потребує уваги", "My own title")
    assert migration.version == 312
