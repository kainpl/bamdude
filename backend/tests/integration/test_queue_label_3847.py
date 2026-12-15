"""A queue job's own label, such as an order number (upstream #3847, G02 N08).

Set when queueing, edited alone or on many jobs, kept by every copy of the job on both tiers, and written as the note of
the print the job starts (``job_lineage.stamp_execution``) so the archive search finds that print by it.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.core import database
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _queued(client, queue_id: int, source_id: int, **extra) -> dict:
    response = await client.post("/api/v1/queue/", json={"queue_id": queue_id, "library_file_id": source_id, **extra})
    assert response.status_code == 200, response.text
    return response.json()


async def _labels(model, ids) -> dict[int, str | None]:
    async with database.async_session() as db:
        return dict((await db.execute(select(model.id, model.label).where(model.id.in_(ids)))).all())


class TestAPrinterJob:
    async def test_is_queued_with_its_label_trimmed(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)

        body = await _queued(committing_client, queue.id, source.id, label="  Order #7652 ")

        assert body["label"] == "Order #7652"
        listed = (await committing_client.get("/api/v1/queue/")).json()
        assert [row["label"] for row in listed if row["id"] == body["id"]] == ["Order #7652"]

    async def test_a_blank_label_is_none_and_a_long_one_is_refused(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)

        assert (await _queued(committing_client, queue.id, source.id, label="   "))["label"] is None
        response = await committing_client.post(
            "/api/v1/queue/", json={"queue_id": queue.id, "library_file_id": source.id, "label": "x" * 101}
        )
        assert response.status_code == 422

    async def test_edit_sets_and_clears_it(self, committing_client, db_session, tmp_path, printer_factory, monkeypatch):
        source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
        item_id = (await _queued(committing_client, queue.id, source.id))["id"]

        response = await committing_client.patch(f"/api/v1/queue/{item_id}", json={"label": "Order 1"})
        assert response.status_code == 200, response.text
        assert response.json()["label"] == "Order 1"

        response = await committing_client.patch(f"/api/v1/queue/{item_id}", json={"label": None})
        assert response.status_code == 200, response.text
        assert response.json()["label"] is None

    async def test_bulk_edit_sets_and_clears_it(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
        ids = [(await _queued(committing_client, queue.id, source.id))["id"] for _ in range(2)]

        response = await committing_client.patch("/api/v1/queue/bulk", json={"item_ids": ids, "label": "Order 9"})
        assert response.status_code == 200, response.text
        assert set((await _labels(PrintQueueItem, ids)).values()) == {"Order 9"}

        response = await committing_client.patch("/api/v1/queue/bulk", json={"item_ids": ids, "label": ""})
        assert response.status_code == 200, response.text
        assert set((await _labels(PrintQueueItem, ids)).values()) == {None}

    async def test_its_clone_keeps_it(self, committing_client, db_session, tmp_path, printer_factory, monkeypatch):
        source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
        item_id = (await _queued(committing_client, queue.id, source.id, label="Order 3"))["id"]

        response = await committing_client.post(f"/api/v1/queue/{item_id}/clone")

        assert response.status_code == 200, response.text
        assert response.json()["label"] == "Order 3"


class TestAnAutoQueueJob:
    async def test_is_queued_edited_and_cloned_with_its_label(
        self, committing_client, db_session, tmp_path, printer_factory, monkeypatch
    ):
        source, _printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
        created = await committing_client.post(
            "/api/v1/auto-queue/", json={"library_file_id": source.id, "label": " Order 5 "}
        )
        assert created.status_code == 200, created.text
        job_id = created.json()["id"]
        assert created.json()["label"] == "Order 5"

        edited = await committing_client.put(f"/api/v1/auto-queue/{job_id}", json={"label": "Order 6"})
        assert edited.status_code == 200, edited.text
        assert edited.json()["label"] == "Order 6"

        cloned = await committing_client.post(f"/api/v1/auto-queue/{job_id}/clone")
        assert cloned.status_code == 200, cloned.text
        assert cloned.json()["label"] == "Order 6"

        cleared = await committing_client.put(f"/api/v1/auto-queue/{job_id}", json={"label": None})
        assert cleared.status_code == 200, cleared.text
        assert (await _labels(AutoQueueItem, [job_id])) == {job_id: None}
