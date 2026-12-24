"""``POST /makerworld/library-status``: which of these models the library already holds (upstream #3527).

Read from the database alone – a page of a collection asks about two hundred models at once, and asking
MakerWorld about each is what the site answers with 429.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.app.models.library import LibraryFile
from backend.app.services.model_providers import makerworld_provider
from backend.tests.integration.test_makerworld_meta_visibility import _admin_headers, _make_user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

URL = "/api/v1/makerworld/library-status"


@pytest.fixture(autouse=True)
def _no_site(monkeypatch):
    async def refuse(self, **_kwargs):
        raise AssertionError("the site must not be asked")

    monkeypatch.setattr(type(makerworld_provider), "build_service", refuse)


async def _file(db, source_url: str | None, *, owner: int | None = None, trashed: bool = False) -> int:
    row = LibraryFile(
        filename="m.3mf",
        file_path=f"m-{source_url}-{owner}-{trashed}.3mf",
        file_size=1,
        file_type="3mf",
        source_type="makerworld",
        source_url=source_url,
        created_by_id=owner,
        deleted_at=datetime.now(timezone.utc).replace(tzinfo=None) if trashed else None,
    )
    db.add(row)
    await db.commit()
    return row.id


async def test_every_asked_model_is_answered(async_client, db_session):
    whole = await _file(db_session, "https://makerworld.com/models/123")
    plate = await _file(db_session, "https://makerworld.com/models/123#profileId-9")
    longer = await _file(db_session, "https://makerworld.com/models/1234#profileId-9")
    await _file(db_session, "https://makerworld.com/models/55", trashed=True)
    await _file(db_session, None)

    response = await async_client.post(URL, json={"model_ids": [123, 55, 1234, 123, 7]}, headers=await _admin_headers())

    assert response.status_code == 200, response.text
    assert response.json() == {"123": [whole, plate], "55": [], "1234": [longer], "7": []}


async def test_a_full_page_is_one_answer_and_more_is_refused(async_client, db_session):
    held = await _file(db_session, "https://makerworld.com/models/200")
    headers = await _admin_headers()

    page = await async_client.post(URL, json={"model_ids": list(range(1, 201))}, headers=headers)
    assert page.status_code == 200, page.text
    assert (len(page.json()), page.json()["200"]) == (200, [held])
    assert (await async_client.post(URL, json={"model_ids": []}, headers=headers)).json() == {}
    assert (await async_client.post(URL, json={"model_ids": list(range(201))}, headers=headers)).status_code == 422


async def test_only_files_the_caller_may_read_are_named(async_client, db_session):
    headers, user_id = await _make_user(
        async_client, username="mw-own", permissions=["makerworld:view", "library:read_own"]
    )
    mine = await _file(db_session, "https://makerworld.com/models/123", owner=user_id)
    other_headers, other = await _make_user(async_client, username="mw-other", permissions=["library:read_own"])
    await _file(db_session, "https://makerworld.com/models/123#profileId-1", owner=other)

    response = await async_client.post(URL, json={"model_ids": [123]}, headers=headers)
    assert response.json() == {"123": [mine]}
    assert (await async_client.post(URL, json={"model_ids": [123]}, headers=other_headers)).status_code == 403


async def test_a_caller_with_no_library_right_is_told_nothing(async_client, db_session):
    headers, _user_id = await _make_user(async_client, username="mw-view", permissions=["makerworld:view"])
    await _file(db_session, "https://makerworld.com/models/123")
    response = await async_client.post(URL, json={"model_ids": [123]}, headers=headers)
    assert (response.status_code, response.json()) == (200, {"123": []})
