"""``GET /queue/todo`` -- what the waiting queues need a person for (upstream #3615, G02 N15).

The printers' live state with the waiting jobs that could go there, the filament holds the schedulers recorded,
and the staged jobs; read by the caller's own rows, printer scope and AutoQueue right, and «Start» offered only
where the caller's start would be accepted.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.services.auto_queue_eligibility import router_row_revision
from backend.app.services.auto_queue_scheduler import auto_queue_scheduler
from backend.app.services.print_scheduler import scheduler as print_scheduler
from backend.app.services.queue_todo import FilamentHold, TodoFilament
from backend.tests.auth_helpers import bind_test_key

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

URL = "/api/v1/queue/todo"
PASSWORD = "UserPass1!"
RED = TodoFilament("PLA", "#FF0000", "Red")


@pytest.fixture
def live(monkeypatch):
    """The printers' live state, as the route reads it: nothing awaiting, no interlock, no failed power-on."""
    from backend.app.api.routes import print_queue
    from backend.app.services.ha_sensor_manager import ha_sensor_manager

    state = {"plate": set(), "interlock": {}, "power": set()}
    monkeypatch.setattr(
        print_queue.printer_manager, "is_awaiting_plate_clear", MagicMock(side_effect=lambda pid: pid in state["plate"])
    )
    monkeypatch.setattr(
        ha_sensor_manager, "blocked_printers", AsyncMock(side_effect=lambda db: dict(state["interlock"]))
    )
    monkeypatch.setattr(print_scheduler, "power_on_failed_printers", lambda: set(state["power"]))
    monkeypatch.setattr(print_scheduler, "_todo_holds", {})
    monkeypatch.setattr(auto_queue_scheduler, "_todo_holds", {})
    return state


async def _printer(db, printer_factory, name, **kwargs):
    printer = await printer_factory(name=name, **kwargs)
    db.add(PrinterQueue(id=printer.id, printer_id=printer.id))
    await db.commit()
    return printer


async def _row(db, printer, position=1, **kwargs) -> PrintQueueItem:
    row = PrintQueueItem(queue_id=printer.id, position=position, status="pending", **kwargs)
    db.add(row)
    await db.commit()
    return row


async def _login(client: AsyncClient, username: str, permissions: list[str], **group) -> dict[str, str]:
    created = await client.post("/api/v1/groups/", json={"name": f"g-{username}", "permissions": permissions, **group})
    assert created.status_code == 201, created.text
    user = await client.post(
        "/api/v1/users/",
        json={"username": username, "password": PASSWORD, "role": "user", "group_ids": [created.json()["id"]]},
    )
    assert user.status_code in (200, 201), user.text
    response = await client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
    token = response.json().get("access_token")
    assert token, response.text
    return {"Authorization": f"Bearer {token}", "X-User-Id": str(user.json()["id"])}


def _entries(body, printer_id=None, model=None):
    for group in body["groups"]:
        if group["printer_id"] == printer_id and (model is None or group["target_model"] == model):
            return {entry["kind"]: entry for entry in group["entries"]}
    return {}


class TestTheList:
    async def test_a_plate_to_confirm_lists_the_jobs_that_could_go_there(
        self, async_client, db_session, printer_factory, archive_factory, live
    ):
        a = await _printer(db_session, printer_factory, "A", require_plate_clear=True)
        b = await _printer(db_session, printer_factory, "B", require_plate_clear=False)
        archive = await archive_factory(a.id, print_name="Bracket")
        row = await _row(db_session, a, archive_id=archive.id)
        await _row(db_session, b)
        live["plate"] |= {a.id, b.id}

        response = await async_client.get(URL)

        assert response.status_code == 200, response.text
        body = response.json()
        # B holds a finished print too, but its plate needs nobody's word.
        assert [g["printer_name"] for g in body["groups"]] == ["A"]
        (job,) = _entries(body, a.id)["plate_clear"]["jobs"]
        assert job == {"queue": "printer", "id": row.id, "name": "Bracket", "can_start": False}
        assert body["count"] == 1

    async def test_an_empty_plate_changer_an_interlock_and_a_failed_power_on(
        self, async_client, db_session, printer_factory, live
    ):
        a = await _printer(
            db_session, printer_factory, "A", swap_mode_enabled=True, plate_capacity=6, plates_remaining=0
        )
        await _row(db_session, a)
        live["interlock"][a.id] = "Enclosure door"
        live["power"].add(a.id)

        entries = _entries((await async_client.get(URL)).json(), a.id)

        assert entries["plate_changer_empty"]["plate_capacity"] == 6
        assert entries["sensor_interlock"]["detail"] == "Enclosure door"
        assert "power_on_failed" in entries

    async def test_a_staged_row_and_a_staged_autoqueue_job(self, async_client, db_session, printer_factory, live):
        a = await _printer(db_session, printer_factory, "A")
        row = await _row(db_session, a, manual_start=True)
        job = AutoQueueItem(status="pending", target_model="X1C", position=1, manual_start=True)
        db_session.add(job)
        await db_session.commit()

        body = (await async_client.get(URL)).json()

        assert _entries(body, a.id)["start_staged"]["jobs"] == [
            {"queue": "printer", "id": row.id, "name": f"#{row.id}", "can_start": True}
        ]
        group = next(g for g in body["groups"] if g["printer_id"] is None)
        assert (group["target_model"], group["entries"][0]["kind"]) == ("X1C", "start_staged")
        assert group["entries"][0]["jobs"][0]["can_start"] is True

    async def test_the_schedulers_holds_are_listed_while_the_rows_carry_them(
        self, async_client, db_session, printer_factory, live
    ):
        a = await _printer(db_session, printer_factory, "A")
        b = await _printer(db_session, printer_factory, "B")
        text = "Waiting for filament on A: PLA Red"
        row = await _row(db_session, a, waiting_reason=text, waiting_reason_code="filament_unavailable")
        job = AutoQueueItem(status="pending", target_model="X1C", position=1)
        db_session.add(job)
        await db_session.commit()
        print_scheduler._todo_holds[row.id] = ("filament_unavailable", text, (RED,))
        auto_queue_scheduler._todo_holds[job.id] = (router_row_revision(job), (FilamentHold(b.id, (RED,)),))

        body = (await async_client.get(URL)).json()

        assert _entries(body, a.id)["load_filament"]["filaments"][0]["color_name"] == "Red"
        (entry,) = next(g for g in body["groups"] if g["printer_id"] is None)["entries"]
        assert entry["printers"] == [{"id": b.id, "name": "B"}]

        # Another writer changed the row's words: the list stops naming the filament.
        row.waiting_reason = "Printer is busy"
        await db_session.commit()
        assert _entries((await async_client.get(URL)).json(), a.id) == {}


class TestWhoReads:
    async def test_an_own_only_reader_sees_their_rows_and_no_autoqueue(
        self, async_client, db_session, printer_factory, live
    ):
        a = await _printer(db_session, printer_factory, "A")
        headers = await _login(async_client, "own-reader", ["queue:read_own", "queue:update_own"])
        mine = await _row(db_session, a, manual_start=True, created_by_id=int(headers["X-User-Id"]))
        await _row(db_session, a, position=2, manual_start=True)
        db_session.add(AutoQueueItem(status="pending", target_model="X1C", position=1, manual_start=True))
        await db_session.commit()

        response = await async_client.get(URL, headers=headers)

        assert response.status_code == 200, response.text
        body = response.json()
        assert [g["printer_id"] for g in body["groups"]] == [a.id]
        assert _entries(body, a.id)["start_staged"]["jobs"] == [
            {"queue": "printer", "id": mine.id, "name": f"#{mine.id}", "can_start": True}
        ]

    async def test_a_reader_without_the_start_right_sees_no_start(
        self, async_client, db_session, printer_factory, live
    ):
        a = await _printer(db_session, printer_factory, "A")
        await _row(db_session, a, manual_start=True)
        db_session.add(AutoQueueItem(status="pending", target_model="X1C", position=1, manual_start=True))
        await db_session.commit()
        headers = await _login(async_client, "viewer", ["queue:read_all", "queue:read"])

        body = (await async_client.get(URL, headers=headers)).json()

        assert [j["can_start"] for g in body["groups"] for e in g["entries"] for j in e["jobs"]] == [False, False]

    async def test_a_limited_group_sees_only_its_printers(self, async_client, db_session, printer_factory, live):
        a = await _printer(db_session, printer_factory, "A", require_plate_clear=True)
        b = await _printer(db_session, printer_factory, "B", require_plate_clear=True)
        await _row(db_session, a)
        await _row(db_session, b)
        live["plate"] |= {a.id, b.id}
        headers = await _login(async_client, "team", ["queue:read_all"], restrict_printers=True, printer_ids=[b.id])

        body = (await async_client.get(URL, headers=headers)).json()

        assert [g["printer_name"] for g in body["groups"]] == ["B"]

    async def test_a_reader_without_a_queue_right_is_refused(self, async_client, live):
        headers = await _login(async_client, "nobody", ["printers:read"])
        assert (await async_client.get(URL, headers=headers)).status_code == 403

    @pytest.mark.parametrize("can_queue", [False, True])
    async def test_a_key_starts_only_with_its_queue_scope(
        self, async_client, db_session, printer_factory, live, can_queue
    ):
        a = await _printer(db_session, printer_factory, "A")
        await _row(db_session, a, manual_start=True)
        raw, key_hash, key_prefix = generate_api_key()
        key = APIKey(
            name=f"todo-{key_prefix}",
            key_hash=key_hash,
            key_prefix=key_prefix,
            enabled=True,
            can_read_status=True,
            can_queue=can_queue,
        )
        await bind_test_key(db_session, key)
        db_session.add(key)
        await db_session.commit()

        response = await async_client.get(URL, headers={"Authorization": f"Bearer {raw}"})

        assert response.status_code == 200, response.text
        (job,) = _entries(response.json(), a.id)["start_staged"]["jobs"]
        assert job["can_start"] is can_queue

    @pytest.mark.parametrize("restricted", [False, True])
    async def test_a_key_restricted_to_printers_sees_no_autoqueue(
        self, async_client, db_session, printer_factory, live, restricted
    ):
        """Review r1 M1: the farm-wide AutoQueue is closed to a key restricted to printers (``api_key_scope``),
        so the To do list names none of its jobs either -- not even one that could go to the key's printer."""
        a = await _printer(db_session, printer_factory, "A")
        await _row(db_session, a, manual_start=True)
        db_session.add(AutoQueueItem(status="pending", target_model="X1C", position=1, manual_start=True))
        raw, key_hash, key_prefix = generate_api_key()
        key = APIKey(
            name=f"todo-{key_prefix}",
            key_hash=key_hash,
            key_prefix=key_prefix,
            enabled=True,
            can_read_status=True,
            can_queue=True,
            printer_ids=[a.id] if restricted else None,
        )
        await bind_test_key(db_session, key)
        db_session.add(key)
        await db_session.commit()
        headers = {"Authorization": f"Bearer {raw}"}

        response = await async_client.get(URL, headers=headers)

        assert response.status_code == 200, response.text
        body = response.json()
        assert "start_staged" in _entries(body, a.id)
        autoqueue_groups = [g for g in body["groups"] if g["printer_id"] is None]
        assert bool(autoqueue_groups) is not restricted
        if restricted:
            assert (await async_client.get("/api/v1/auto-queue/", headers=headers)).status_code == 403
