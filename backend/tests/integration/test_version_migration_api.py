"""The move-to-a-new-version API (spec library-file-new-version r3, §3–§4).

``preview`` reads what moving a file's waiting work would do; ``apply`` does it for the revision the operator saw,
or answers 409 with a code. Each consequence asks its own right: the order lines (``orders:update``), the new
AutoQueue prints (``queue:create``), the removed jobs (``queue:delete_*``).
"""

from __future__ import annotations

import pytest

from backend.app.models.auto_queue import AutoQueueItem
from backend.tests.integration.test_media_token import _make_user
from backend.tests.integration.test_swap_library_ingest import clean_spool_state, sessions  # noqa: F401
from backend.tests.integration.test_version_migration_apply import (
    NEW,
    OLD,
    a_file,
    a_line,
    a_printer,
    auto_row,
    fresh,
    old_source,
    printer_row,
)

pytestmark = pytest.mark.integration


def url(file, action: str) -> str:
    return f"/api/v1/library/files/{file.id}/version-migration/{action}"


async def test_preview_then_apply_moves_the_job(async_client, db_session, sessions):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    job = auto_row(file, source)
    db_session.add(job)
    await db_session.commit()

    pre = await async_client.post(url(file, "preview"), json={})
    assert pre.status_code == 200, pre.text
    body = pre.json()
    assert [(j["table"], j["id"], j["action"]) for j in body["jobs"]] == [("auto_queue", job.id, "move")]

    done = await async_client.post(url(file, "apply"), json={"revision": body["revision"], "decide": {}})

    assert done.status_code == 200, done.text
    assert done.json() == {"moved": 1, "added": 0, "removed": 0, "kept": 0}
    assert (await fresh(sessions, AutoQueueItem, job.id)).queue_source_id != source.id


async def test_apply_with_a_stale_revision_is_409(async_client, db_session, sessions):  # noqa: F811
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    job = auto_row(file, source)
    db_session.add(job)
    await db_session.commit()

    resp = await async_client.post(url(file, "apply"), json={"revision": "stale", "decide": {}})

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["error"] == "version_preview_changed"
    assert (await fresh(sessions, AutoQueueItem, job.id)).queue_source_id == source.id


async def test_preview_of_a_missing_file_is_404(async_client):
    resp = await async_client.post("/api/v1/library/files/987654/version-migration/preview", json={})
    assert resp.status_code == 404, resp.text


async def test_unknown_decision_is_422(async_client, db_session):
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    await db_session.commit()

    resp = await async_client.post(url(file, "apply"), json={"revision": "r", "decide": {"auto_queue:1": "explode"}})

    assert resp.status_code == 422, resp.text


async def test_order_line_work_needs_orders_update(async_client, db_session, sessions):  # noqa: F811
    jwt, _uid = await _make_user(
        async_client,
        username="migration_no_orders",
        permissions=["library:read_all", "queue:read", "queue:update_all", "queue:create", "queue:delete_all"],
    )
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    line = await a_line(db_session, file, 4)
    job = auto_row(file, source, line=line)
    db_session.add(job)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {jwt}"}
    revision = (await async_client.post(url(file, "preview"), json={}, headers=headers)).json()["revision"]

    resp = await async_client.post(url(file, "apply"), json={"revision": revision, "decide": {}}, headers=headers)

    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["right"] == "orders:update"
    assert (await fresh(sessions, AutoQueueItem, job.id)).queue_source_id == source.id


async def test_preview_needs_a_queue_update_right(async_client, db_session):
    jwt, _uid = await _make_user(async_client, username="migration_reader", permissions=["library:read_all"])
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    await db_session.commit()

    resp = await async_client.post(url(file, "preview"), json={}, headers={"Authorization": f"Bearer {jwt}"})

    assert resp.status_code == 403, resp.text


async def test_jobs_on_printers_outside_the_callers_scope_are_counted_not_listed(
    async_client,
    db_session,
    sessions,
    printer_factory,  # noqa: F811
):
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    mine = await a_printer(printer_factory, db_session, name="Mine")
    theirs = await a_printer(printer_factory, db_session, name="Theirs")
    seen = printer_row(mine, file, source)
    hidden = printer_row(theirs, file, source)
    db_session.add_all([seen, hidden])
    await db_session.commit()
    created = await async_client.post(
        "/api/v1/api-keys/",
        json={"name": "only-mine", "can_queue": True, "can_read_status": True, "printer_ids": [mine.id]},
    )
    assert created.status_code == 200, created.text

    resp = await async_client.post(url(file, "preview"), json={}, headers={"X-API-Key": created.json()["key"]})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [(j["table"], j["id"]) for j in body["jobs"]] == [("print_queue", seen.id)]
    assert body["hidden_jobs"] == 1


async def test_order_figures_need_the_right_to_read_orders(async_client, db_session, sessions):  # noqa: F811
    """An order line's need and what moving would add or remove are order figures: a caller who may move the queue
    but not read orders sees the jobs, never the lines."""
    jwt, _uid = await _make_user(
        async_client,
        username="migration_no_order_reader",
        permissions=["library:read_all", "queue:read", "queue:update_all"],
    )
    file = await a_file(db_session, NEW, previous=OLD, pairs={"1": 1})
    source = await old_source(db_session, OLD)
    line = await a_line(db_session, file, 4)
    job = auto_row(file, source, line=line)
    db_session.add(job)
    await db_session.commit()

    resp = await async_client.post(url(file, "preview"), json={}, headers={"Authorization": f"Bearer {jwt}"})
    admin = await async_client.post(url(file, "preview"), json={})

    assert resp.status_code == 200, resp.text
    assert [j["id"] for j in resp.json()["jobs"]] == [job.id]
    assert resp.json()["lines"] == []
    assert admin.json()["lines"] != []
