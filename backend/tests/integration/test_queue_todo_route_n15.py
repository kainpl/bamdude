"""``GET /queue/todo`` -- what the waiting queues need a person for (upstream #3615, G02 N15).

The printers' live state with the waiting jobs that could go there, the filament holds the schedulers recorded,
and the staged jobs; read by the caller's own rows, printer scope and AutoQueue right, and «Start» offered only
where the caller's start would be accepted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.print_usage_event import PrintUsageEvent
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.spool import Spool
from backend.app.services.auto_queue_eligibility import router_row_revision
from backend.app.services.auto_queue_scheduler import auto_queue_scheduler
from backend.app.services.hms_catalogue import describe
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

    async def test_a_job_scheduled_for_later_asks_for_nothing_yet(
        self, async_client, db_session, printer_factory, live
    ):
        """Upstream #3968: it waits for the clock, and no pass looks at it before its time."""
        a = await _printer(db_session, printer_factory, "A", require_plate_clear=True)
        later = datetime.now(timezone.utc) + timedelta(hours=3)
        row = await _row(db_session, a, scheduled_time=later, manual_start=True)
        job = AutoQueueItem(status="pending", target_model="X1C", position=1, manual_start=True, scheduled_time=later)
        db_session.add(job)
        await db_session.commit()
        live["plate"].add(a.id)

        assert (await async_client.get(URL)).json() == {"count": 0, "groups": []}

        row.scheduled_time = job.scheduled_time = datetime.now(timezone.utc) - timedelta(minutes=1)
        await db_session.commit()
        body = (await async_client.get(URL)).json()
        assert set(_entries(body, a.id)) == {"plate_clear", "start_staged"}
        assert _entries(body, None, "X1C")["start_staged"]["jobs"][0]["id"] == job.id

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


RUNOUT = "0700220000020001"


class TestAPrintPausedForFilament:
    """A print standing paused for filament is on the list by itself, whether or not anything waits behind it."""

    @pytest.fixture
    def paused(self, live, monkeypatch):
        from backend.app.api.routes import print_queue

        held: dict[int, SimpleNamespace] = {}

        def pause(printer, *codes):
            errors = [
                SimpleNamespace(full_code=code, short_code=f"{code[:4]}_{code[-4:]}") for code in codes or (RUNOUT,)
            ]
            held[printer.id] = SimpleNamespace(
                connected=True, state="PAUSE", pause_reason="hms_other", hms_errors=errors
            )

        monkeypatch.setattr(print_queue.printer_manager, "get_status", lambda pid: held.get(pid))
        monkeypatch.setattr(
            print_queue.printer_manager, "get_printer", lambda pid: SimpleNamespace(serial_number="094TEST")
        )
        return pause

    async def _printing(self, db, printer, archive, **kwargs):
        row = await _row(db, printer, archive_id=archive.id, **kwargs)
        row.status = "printing"
        await db.commit()
        return row

    async def test_it_names_the_print_the_message_and_the_reel(
        self, async_client, db_session, printer_factory, archive_factory, paused
    ):
        a = await _printer(db_session, printer_factory, "A")
        archive = await archive_factory(a.id, print_name="Bracket", status="printing")
        row = await self._printing(db_session, a, archive)
        spool = Spool(material="PLA", subtype="Matte", color_name="Red", rgba="FF0000FF")
        db_session.add(spool)
        await db_session.flush()
        backup = Spool(material="PETG")
        db_session.add(backup)
        await db_session.flush()
        for event, kind, spool_id in (
            ("runout", "pause", spool.id),
            ("runout", "autoswitch", backup.id),
            ("runout", "manual", backup.id),
            ("pause", None, None),
        ):
            db_session.add(
                PrintUsageEvent(
                    printer_id=a.id, archive_id=archive.id, layer_num=5, event=event, kind=kind, spool_id=spool_id
                )
            )
        await db_session.commit()
        # The model's catalogue has no text for the general code; the slot's own code has one.
        paused(a, "03008004", RUNOUT)

        body = (await async_client.get(URL)).json()

        entry = _entries(body, a.id)["filament_runout"]
        assert entry["jobs"] == [{"queue": "printer", "id": row.id, "name": "Bracket", "can_start": False}]
        assert entry["detail"] == describe("094", RUNOUT, RUNOUT, "en")
        uk = (await async_client.get(URL, headers={"X-BamDude-Language": "uk"})).json()
        assert _entries(uk, a.id)["filament_runout"]["detail"] == describe("094", RUNOUT, RUNOUT, "uk")
        (filament,) = entry["filaments"]
        assert (filament["type"], filament["color"], filament["color_name"]) == ("PLA Matte", "#FF0000", "Red")
        assert body["count"] == 1

    async def test_a_reel_of_an_earlier_pause_is_not_named(
        self, async_client, db_session, printer_factory, archive_factory, paused
    ):
        a = await _printer(db_session, printer_factory, "A")
        archive = await archive_factory(a.id, status="printing")
        spool = Spool(material="PLA")
        db_session.add(spool)
        await db_session.flush()
        for event, kind, spool_id in (("runout", "pause", spool.id), ("resume", None, None)):
            db_session.add(
                PrintUsageEvent(
                    printer_id=a.id, archive_id=archive.id, layer_num=5, event=event, kind=kind, spool_id=spool_id
                )
            )
        await db_session.commit()
        paused(a)

        entry = _entries((await async_client.get(URL)).json(), a.id)["filament_runout"]

        assert (entry["jobs"], entry["filaments"]) == ([], [])

    async def test_an_own_only_reader_is_told_of_their_own_print_or_the_one_before_their_job(
        self, async_client, db_session, printer_factory, archive_factory, paused
    ):
        headers = await _login(async_client, "own-paused", ["queue:read_own"])
        me = int(headers["X-User-Id"])
        rows = {}
        for name, owner in (("mine", me), ("others", None), ("before mine", None)):
            printer = await _printer(db_session, printer_factory, name)
            archive = await archive_factory(printer.id, print_name=name, status="printing")
            rows[name] = await self._printing(db_session, printer, archive, created_by_id=owner)
            paused(printer)
        waiting = await _row(db_session, printer, position=2, created_by_id=me)

        body = (await async_client.get(URL, headers=headers)).json()

        listed = {g["printer_name"]: [j["id"] for j in g["entries"][0]["jobs"]] for g in body["groups"]}
        assert listed == {"mine": [rows["mine"].id], "before mine": [waiting.id]}

    async def test_a_limited_group_is_told_of_its_printers_only(
        self, async_client, db_session, printer_factory, paused
    ):
        a = await _printer(db_session, printer_factory, "A")
        b = await _printer(db_session, printer_factory, "B")
        paused(a)
        paused(b)
        headers = await _login(async_client, "crew", ["queue:read_all"], restrict_printers=True, printer_ids=[b.id])

        body = (await async_client.get(URL, headers=headers)).json()

        assert [g["printer_name"] for g in body["groups"]] == ["B"]
