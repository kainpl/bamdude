"""«Remove from the library once it has started printing» asks the library's delete right at every door (N07).

Upstream #3880. The printer queue's add and its Run next, the AutoQueue's add and a direct print of a library
file take the request; each asks ``library_cleanup_rights.ensure_may_remove`` with the caller's own credentials,
the rule of the library's Delete: ``library:delete_all`` for any file, ``library:delete_own`` for the caller's own.
A refusal writes nothing, and a file the caller may not read is the queue's own 404, never the refusal.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.services.library_identity import LibraryIdentity
from backend.tests.integration.test_dispatch_without_original import PLATE, a_sliced_file
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

PASSWORD = "UserPass1!"
REFUSAL = (
    "Removing the file from the library once it prints needs library:delete_all, or library:delete_own on your own file"
)


async def _login(client: AsyncClient, username: str, permissions: list[str]) -> tuple[dict[str, str], int]:
    group = await client.post("/api/v1/groups/", json={"name": f"g-{username}", "permissions": permissions})
    assert group.status_code == 201, group.text
    user = await client.post(
        "/api/v1/users/",
        json={"username": username, "password": PASSWORD, "role": "user", "group_ids": [group.json()["id"]]},
    )
    assert user.status_code in (200, 201), user.text
    response = await client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
    token = response.json().get("access_token")
    assert token, response.text
    return {"Authorization": f"Bearer {token}"}, user.json()["id"]


async def _file(db, tmp_path, owner_id: int | None, name: str) -> LibraryFile:
    path = a_sliced_file(tmp_path / name)
    row = LibraryFile(
        filename=path.name,
        file_path=str(path),
        file_size=path.stat().st_size,
        file_type="gcode",
        file_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
        created_by_id=owner_id,
    )
    db.add(row)
    await db.commit()
    return row


def _queue_body(queue_id: int, file_id: int, **extra) -> dict:
    return {"queue_id": queue_id, "library_file_id": file_id, "plate_id": PLATE, **extra}


async def _rows(db, model) -> list:
    """The rows as committed now, read over whatever the session holds."""
    query = select(model).order_by(model.id).execution_options(populate_existing=True)
    return list((await db.execute(query)).scalars().all())


async def test_the_printer_queue_refuses_the_removal_without_the_delete_right(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch
):
    _source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    headers, user_id = await _login(committing_client, "olena", ["queue:create", "library:read_own"])
    own = await _file(db_session, tmp_path, user_id, "own.gcode.3mf")

    refused = await committing_client.post(
        "/api/v1/queue/", json=_queue_body(queue.id, own.id, cleanup_library_after_dispatch=True), headers=headers
    )

    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSAL
    assert await _rows(db_session, PrintQueueItem) == []
    # The same add without the removal is the caller's to make: the refusal is about the removal alone.
    queued = await committing_client.post("/api/v1/queue/", json=_queue_body(queue.id, own.id), headers=headers)
    assert queued.status_code == 200, queued.text
    assert [row.cleanup_library_identity for row in await _rows(db_session, PrintQueueItem)] == [None]


@pytest.mark.parametrize("right", ["library:delete_own", "library:delete_all"])
async def test_the_right_decides_whose_file_may_be_removed(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, right
):
    _source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    _other_headers, other_id = await _login(committing_client, "taras", ["queue:create", "library:read_own"])
    headers, user_id = await _login(committing_client, "petro", ["queue:create", "library:read_all", right])
    own = await _file(db_session, tmp_path, user_id, "own.gcode.3mf")
    theirs = await _file(db_session, tmp_path, other_id, "theirs.gcode.3mf")
    ownerless = await _file(db_session, tmp_path, None, "ownerless.gcode.3mf")

    answers = {}
    for row in (own, theirs, ownerless):
        response = await committing_client.post(
            "/api/v1/queue/", json=_queue_body(queue.id, row.id, cleanup_library_after_dispatch=True), headers=headers
        )
        answers[row.filename] = response.status_code

    everyone = right == "library:delete_all"
    assert answers == {
        "own.gcode.3mf": 200,
        "theirs.gcode.3mf": 200 if everyone else 403,
        "ownerless.gcode.3mf": 200 if everyone else 403,
    }
    stored = {row.library_file_id: row.cleanup_library_identity for row in await _rows(db_session, PrintQueueItem)}
    for row in (own, theirs, ownerless) if everyone else (own,):
        await db_session.refresh(row)
        assert stored[row.id] == asdict(LibraryIdentity.capture(row))
    assert len(stored) == (3 if everyone else 1)


async def test_a_file_the_caller_may_not_read_is_the_queues_404_not_the_refusal(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch
):
    _source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    _owner_headers, owner_id = await _login(committing_client, "owner", ["queue:create", "library:read_own"])
    headers, _user_id = await _login(committing_client, "reader", ["queue:create", "library:read_own"])
    theirs = await _file(db_session, tmp_path, owner_id, "theirs.gcode.3mf")

    response = await committing_client.post(
        "/api/v1/queue/", json=_queue_body(queue.id, theirs.id, cleanup_library_after_dispatch=True), headers=headers
    )

    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Library file not found"


async def test_run_next_and_the_autoqueue_ask_the_same_right(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch
):
    _source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    headers, user_id = await _login(committing_client, "ivan", ["queue:create", "queue:reorder", "library:read_own"])
    own = await _file(db_session, tmp_path, user_id, "own.gcode.3mf")

    run_next = await committing_client.post(
        "/api/v1/queue/next-block",
        json={"items": [_queue_body(queue.id, own.id, enqueue_position="next", cleanup_library_after_dispatch=True)]},
        headers=headers,
    )
    auto = await committing_client.post(
        "/api/v1/auto-queue/",
        json={"library_file_id": own.id, "plate_ids": [PLATE], "cleanup_library_after_dispatch": True},
        headers=headers,
    )

    assert (run_next.status_code, run_next.json()["detail"]) == (403, REFUSAL)
    assert (auto.status_code, auto.json()["detail"]) == (403, REFUSAL)
    assert await _rows(db_session, PrintQueueItem) == []
    assert await _rows(db_session, AutoQueueItem) == []


async def test_the_autoqueue_stores_the_files_incarnation_for_a_caller_who_may_delete_it(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch
):
    await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    headers, user_id = await _login(
        committing_client, "maria", ["queue:create", "library:read_own", "library:delete_own"]
    )
    own = await _file(db_session, tmp_path, user_id, "own.gcode.3mf")

    response = await committing_client.post(
        "/api/v1/auto-queue/",
        json={"library_file_id": own.id, "plate_ids": [PLATE], "cleanup_library_after_dispatch": True},
        headers=headers,
    )

    assert response.status_code in (200, 201), response.text
    await db_session.refresh(own)
    assert [row.cleanup_library_identity for row in await _rows(db_session, AutoQueueItem)] == [
        asdict(LibraryIdentity.capture(own))
    ]


async def test_a_direct_print_asks_the_right_it_never_asked(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch
):
    _source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    headers, user_id = await _login(committing_client, "andrii", ["printers:control", "library:read_own"])
    own = await _file(db_session, tmp_path, user_id, "own.gcode.3mf")

    response = await committing_client.post(
        f"/api/v1/library/files/{own.id}/print",
        params={"printer_id": printer.id},
        json={"cleanup_library_after_dispatch": True},
        headers=headers,
    )

    assert (response.status_code, response.json()["detail"]) == (403, REFUSAL)
    assert await _rows(db_session, PrintQueueItem) == []


@pytest.mark.parametrize("bond", ["link", "plate", "origin_only"])
async def test_a_file_a_workshop_product_prints_from_is_refused(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, bond
):
    """The removal is for good, and the product's plates would go with the file (review r1 #1). A product only made
    from the file (its origin, no plate, no link) does not print from it: removing the file clears that origin,
    as the File Manager's delete does, so it is no refusal (review r2 #3)."""
    from sqlalchemy import insert

    from backend.app.models.product import Product, ProductPlate, product_files

    _source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    headers, user_id = await _login(
        committing_client, "oksana", ["queue:create", "library:read_own", "library:delete_own"]
    )
    own = await _file(db_session, tmp_path, user_id, "own.gcode.3mf")
    product = Product(name="Bracket", origin_file_id=own.id if bond == "origin_only" else None)
    db_session.add(product)
    await db_session.flush()
    if bond == "link":
        await db_session.execute(insert(product_files).values(product_id=product.id, library_file_id=own.id))
    if bond == "plate":
        db_session.add(ProductPlate(product_id=product.id, library_file_id=own.id, plate_index=PLATE))
    await db_session.commit()

    answer = await committing_client.post(
        "/api/v1/queue/", json=_queue_body(queue.id, own.id, cleanup_library_after_dispatch=True), headers=headers
    )

    if bond == "origin_only":
        assert answer.status_code == 200, answer.text
        (row,) = await _rows(db_session, PrintQueueItem)
        assert row.cleanup_library_identity is not None
        return
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"] == (
        "A Workshop product prints from this file, so it cannot be removed from the library once it prints"
    )
    assert await _rows(db_session, PrintQueueItem) == []


@pytest.mark.parametrize(
    ("owner_rights", "may_manage_library", "status"),
    [
        # A key has no person of its own: delete_own never applies, even to its owner's own file.
        (["library:delete_own"], True, 403),
        # Its own scope narrows its owner's right.
        (["library:delete_all"], False, 403),
        (["library:delete_all"], True, 200),
    ],
)
async def test_an_api_key_asks_it_with_delete_all_of_its_scope_and_its_owner(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch, owner_rights, may_manage_library, status
):
    from backend.tests.integration.test_workshop_library_rights import _key, _user

    _source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    owner = await _user(db_session, "key_owner", ["queue:create", "library:read_all", *owner_rights])
    raw = await _key(db_session, owner, can_queue=True, can_read_status=True, can_manage_library=may_manage_library)
    own = await _file(db_session, tmp_path, owner.id, "own.gcode.3mf")
    committing_client.headers.pop("Authorization", None)

    response = await committing_client.post(
        "/api/v1/queue/",
        json=_queue_body(queue.id, own.id, cleanup_library_after_dispatch=True),
        headers={"X-API-Key": raw},
    )

    assert response.status_code == status, response.text
    stored = [row.cleanup_library_identity for row in await _rows(db_session, PrintQueueItem)]
    if status == 200:
        await db_session.refresh(own)
        assert stored == [asdict(LibraryIdentity.capture(own))]
    else:
        assert (stored, response.json()["detail"]) == ([], REFUSAL)


async def test_a_direct_print_of_several_copies_carries_it_to_every_copy(
    committing_client, db_session, tmp_path, printer_factory, monkeypatch
):
    """Several copies of a direct print go through the queue; each carries the removal, as a queue add's do."""
    _source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    headers, user_id = await _login(
        committing_client,
        "bohdan",
        ["printers:control", "queue:create", "library:read_own", "library:delete_own"],
    )
    own = await _file(db_session, tmp_path, user_id, "own.gcode.3mf")

    response = await committing_client.post(
        f"/api/v1/library/files/{own.id}/print",
        params={"printer_id": printer.id},
        json={"cleanup_library_after_dispatch": True, "quantity": 2, "plate_id": PLATE},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["queued_copies"] == 2
    await db_session.refresh(own)
    assert [row.cleanup_library_identity for row in await _rows(db_session, PrintQueueItem)] == [
        asdict(LibraryIdentity.capture(own))
    ] * 2
