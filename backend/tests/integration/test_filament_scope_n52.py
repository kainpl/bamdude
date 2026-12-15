"""N52: a group of people limited to some filaments (spec r3, upstream Bambuddy #3522).

The farm below: a P1P whose only spool is a PLA on the external holder, a library file whose
plate prints one PLA channel, and bob — an Operator who is also in "Team", a group that blocks
PLA. The rule itself and the router are pinned in
``tests/unit/services/test_filament_scope_routing.py``; here the readers, the doors, the work
done later on a person's behalf, and what the print dialog is told.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.user import User
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

PASSWORD = "UserPass1!"
NO_PLA = [{"match": "material", "value": "PLA"}]
NO_GFL99 = [{"match": "filament_id", "value": "GFL99"}]
CYRILLIC = re.compile(r"[\u0400-\u04ff]")


async def _group_id(client: AsyncClient, name: str) -> int:
    response = await client.get("/api/v1/groups/")
    assert response.status_code == 200, response.text
    return next(g["id"] for g in response.json() if g["name"] == name)


async def _login(client: AsyncClient, username: str) -> dict[str, str]:
    response = await client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
    token = response.json().get("access_token")
    assert token, response.text
    return {"Authorization": f"Bearer {token}"}


def _tray(mqtt, *, idx: str = "") -> None:
    """The external spool: PLA, with this slicer filament id."""
    mqtt._process_message(
        {"print": {"vt_tray": {"id": 254, "tray_type": "PLA", "tray_color": "0000FF", "tray_info_idx": idx}}}
    )


async def _count(db, model) -> int:
    return await db.scalar(select(func.count()).select_from(model))


@pytest.fixture
async def farm(committing_client, db_session, tmp_path, printer_factory, monkeypatch):
    source, printer, queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    team = await committing_client.post(
        "/api/v1/groups/",
        json={
            "name": "Team",
            "permissions": ["queue:update_all", "api_keys:create"],
            "restrict_filaments": True,
            "filament_rule_mode": "block",
            "filament_rules": NO_PLA,
        },
    )
    assert team.status_code == 201, team.text
    operators = await _group_id(committing_client, "Operators")
    user = await committing_client.post(
        "/api/v1/users/",
        json={"username": "bob", "password": PASSWORD, "role": "user", "group_ids": [operators, team.json()["id"]]},
    )
    assert user.status_code in (200, 201), user.text
    # Ids, not rows: a test that expires the session must not lazy-load a row outside the greenlet.
    return SimpleNamespace(
        source_id=source.id,
        printer_id=printer.id,
        queue_id=queue.id,
        mqtt=mqtt,
        team=team.json()["id"],
        bob_id=user.json()["id"],
        bob=await _login(committing_client, "bob"),
    )


async def _rules(client: AsyncClient, farm, rules=None, *, restrict: bool = True) -> None:
    body: dict = {"restrict_filaments": restrict}
    if rules is not None:
        body.update(filament_rule_mode="block", filament_rules=rules)
    response = await client.patch(f"/api/v1/groups/{farm.team}", json=body)
    assert response.status_code == 200, response.text


async def _admin_job(client: AsyncClient, farm, *, auto: bool = False) -> int:
    if auto:
        response = await client.post("/api/v1/auto-queue/", json={"library_file_id": farm.source_id})
    else:
        response = await client.post(
            "/api/v1/queue/", json={"queue_id": farm.queue_id, "library_file_id": farm.source_id}
        )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _authored_by(db, model, row_id: int, user_id: int | None) -> None:
    await db.execute(update(model).where(model.id == row_id).values(created_by_id=user_id))
    await db.commit()


def _refusal(response) -> dict:
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "filament_not_allowed", detail
    assert "PLA" in detail["message"]
    return detail


# --------------------------------------------------------------------------- #
# The readers (§4)
# --------------------------------------------------------------------------- #


class TestTheReaders:
    async def test_an_admin_and_a_person_in_no_limited_group_may_use_every_filament(self, farm, db_session):
        from backend.app.core.filament_scope import user_filament_scope

        admin = await db_session.scalar(select(User).where(User.username == "test_admin"))
        assert (await user_filament_scope(db_session, admin)).unrestricted
        bob = await db_session.get(User, farm.bob_id)
        scope = await user_filament_scope(db_session, bob)
        assert not scope.unrestricted and not scope.allows("PLA", None) and scope.allows("PETG", None)

    async def test_a_deactivated_person_is_held_to_their_groups(self, farm, db_session):
        """Р5: activity is not read — a deactivated person's queued jobs keep their groups' rules."""
        from backend.app.core.filament_scope import author_filament_scope

        await db_session.execute(update(User).where(User.id == farm.bob_id).values(is_active=False))
        await db_session.commit()
        assert not (await author_filament_scope(db_session, farm.bob_id)).allows("PLA", None)

    async def test_no_author_is_every_filament_and_a_missing_one_none(self, db_session):
        from backend.app.core.filament_scope import author_filament_scope

        assert (await author_filament_scope(db_session, None)).unrestricted
        assert not (await author_filament_scope(db_session, 999_999)).allows("PLA", None)

    async def test_a_key_is_its_owner_and_a_server_writer_its_fallback(self, farm, db_session):
        from backend.app.core.filament_scope import key_filament_scope, writer_filament_scope

        bob = await db_session.get(User, farm.bob_id)
        assert not (await key_filament_scope(db_session, bob)).allows("PLA", None)
        assert not (await writer_filament_scope(db_session, None, bob)).allows("PLA", None)
        assert (await writer_filament_scope(db_session, None)).unrestricted

    async def test_a_chat_is_its_group_and_its_person(self, farm, db_session):
        from backend.app.core.filament_scope import chat_filament_scope

        bob = await db_session.get(User, farm.bob_id)
        group = SimpleNamespace(
            name="Chat",
            restrict_filaments=True,
            filament_rule_mode="allow",
            filament_rules=[{"match": "material", "value": "PLA"}, {"match": "material", "value": "PETG"}],
        )
        chat = await chat_filament_scope(db_session, SimpleNamespace(group=group, user_id=bob.id, user=bob))
        assert chat.allows("PETG", None)
        assert not chat.allows("PLA", None)  # bob may not
        assert not chat.allows("ABS", None)  # the chat's group does not allow it
        unlinked = await chat_filament_scope(db_session, SimpleNamespace(group=None, user_id=None, user=None))
        assert unlinked.unrestricted
        gone = await chat_filament_scope(db_session, SimpleNamespace(group=None, user_id=999_999, user=None))
        assert not gone.allows("PETG", None)


# --------------------------------------------------------------------------- #
# The group editor (§6.6)
# --------------------------------------------------------------------------- #


class TestTheGroupEditor:
    async def test_the_rules_are_stored_clean_and_shown(self, committing_client, farm):
        shown = (await committing_client.get(f"/api/v1/groups/{farm.team}")).json()
        assert (shown["restrict_filaments"], shown["filament_rule_mode"], shown["filament_rules"]) == (
            True,
            "block",
            NO_PLA,
        )
        changed = await committing_client.patch(
            f"/api/v1/groups/{farm.team}",
            json={
                "filament_rule_mode": "allow",
                "filament_rules": [{"match": "material", "value": " petg "}, {"match": "material", "value": "PETG"}],
            },
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["filament_rules"] == [{"match": "material", "value": "PETG"}]
        # Switched off, the group keeps its rules for the next time.
        off = await committing_client.patch(f"/api/v1/groups/{farm.team}", json={"restrict_filaments": False})
        assert (off.json()["restrict_filaments"], off.json()["filament_rule_mode"]) == (False, "allow")
        assert off.json()["filament_rules"] == [{"match": "material", "value": "PETG"}]

    async def test_administrators_cannot_be_limited(self, committing_client):
        admins = await _group_id(committing_client, "Administrators")
        response = await committing_client.patch(f"/api/v1/groups/{admins}", json={"restrict_filaments": True})
        assert response.status_code == 400, response.text
        assert (await committing_client.get(f"/api/v1/groups/{admins}")).json()["restrict_filaments"] is False

    @pytest.mark.parametrize(
        "rule",
        [
            {"match": "material", "value": "  "},
            {"match": "colour", "value": "red"},
            {"match": "material", "value": "X" * 65},
        ],
    )
    async def test_a_rule_that_names_nothing_is_refused(self, committing_client, farm, rule):
        response = await committing_client.patch(f"/api/v1/groups/{farm.team}", json={"filament_rules": [rule]})
        assert response.status_code == 422, response.text


# --------------------------------------------------------------------------- #
# The doors (§6.3)
# --------------------------------------------------------------------------- #


class TestTheDoors:
    async def test_a_person_is_refused_a_job_their_group_blocks_and_nothing_is_written(
        self, committing_client, farm, db_session
    ):
        body = {"queue_id": farm.queue_id, "library_file_id": farm.source_id}
        _refusal(await committing_client.post("/api/v1/queue/", json=body, headers=farm.bob))
        _refusal(
            await committing_client.post(
                "/api/v1/auto-queue/", json={"library_file_id": farm.source_id}, headers=farm.bob
            )
        )
        assert await _count(db_session, PrintQueueItem) == 0
        assert await _count(db_session, AutoQueueItem) == 0
        # The administrator, in no limited group, is not.
        assert (await committing_client.post("/api/v1/queue/", json=body)).status_code == 200

    async def test_a_key_is_judged_by_its_owner(self, committing_client, farm, db_session):
        created = await committing_client.post(
            "/api/v1/api-keys/", json={"name": "bob's", "can_queue": True}, headers=farm.bob
        )
        assert created.status_code in (200, 201), created.text
        key = {"X-API-Key": created.json()["key"]}
        _refusal(
            await committing_client.post(
                "/api/v1/queue/", json={"queue_id": farm.queue_id, "library_file_id": farm.source_id}, headers=key
            )
        )
        assert await _count(db_session, PrintQueueItem) == 0

    async def test_a_limited_editor_reschedules_anyones_job_but_cannot_change_what_it_asks_for(
        self, committing_client, farm
    ):
        row = await _admin_job(committing_client, farm)
        later = {"scheduled_time": "2030-01-01T00:00:00Z"}
        moved = await committing_client.patch(f"/api/v1/queue/{row}", json=later, headers=farm.bob)
        assert moved.status_code == 200, moved.text
        rerouted = await committing_client.patch(
            f"/api/v1/queue/{row}",
            json={"filament_overrides": [{"slot_id": 3, "type": "PLA", "color": "#00FF00"}]},
            headers=farm.bob,
        )
        _refusal(rerouted)

    async def test_the_auto_queue_edit_is_a_door_too(self, committing_client, farm):
        job = await _admin_job(committing_client, farm, auto=True)
        moved = await committing_client.put(
            f"/api/v1/auto-queue/{job}", json={"scheduled_time": "2030-01-01T00:00:00Z"}, headers=farm.bob
        )
        assert moved.status_code == 200, moved.text
        _refusal(
            await committing_client.put(
                f"/api/v1/auto-queue/{job}",
                json={"filament_overrides": [{"slot_id": 3, "type": "PLA", "color": "#00FF00"}]},
                headers=farm.bob,
            )
        )

    async def test_the_auto_queue_clone_is_a_door_too(self, committing_client, farm, db_session):
        """G02 N11: the cloner becomes the copy's author, so a copy of a job bob may see but not print is
        refused to bob and nothing is written; the administrator's copy is made."""
        job = await _admin_job(committing_client, farm, auto=True)
        await _authored_by(db_session, AutoQueueItem, job, farm.bob_id)
        _refusal(await committing_client.post(f"/api/v1/auto-queue/{job}/clone", headers=farm.bob))
        assert await _count(db_session, AutoQueueItem) == 1
        assert (await committing_client.post(f"/api/v1/auto-queue/{job}/clone")).status_code == 200
        assert await _count(db_session, AutoQueueItem) == 2

    async def test_a_legacy_rows_overrides_sent_back_unchanged_are_no_change(self, committing_client, farm, db_session):
        """A row stored before the schema filled in every key: the dialog sends the same overrides
        back with all of them, and rescheduling it stays the editor's to do."""
        job = await _admin_job(committing_client, farm, auto=True)
        legacy = [{"slot_id": 3, "type": "PLA", "color": "#00FF00"}]
        await db_session.execute(
            update(AutoQueueItem).where(AutoQueueItem.id == job).values(filament_overrides=json.dumps(legacy))
        )
        await db_session.commit()
        same = [{**legacy[0], "tray_info_idx": None, "force_color_match": False}]
        moved = await committing_client.put(
            f"/api/v1/auto-queue/{job}",
            json={"scheduled_time": "2030-01-01T00:00:00Z", "filament_overrides": same},
            headers=farm.bob,
        )
        assert moved.status_code == 200, moved.text

    async def test_a_direct_print_is_refused_in_its_claim_and_nothing_is_sent(
        self, committing_client, farm, db_session, sessions
    ):
        response = await committing_client.post(
            f"/api/v1/library/files/{farm.source_id}/print?printer_id={farm.printer_id}", headers=farm.bob
        )
        _refusal(response)
        assert await _count(db_session, PrintQueueItem) == 0
        farm.mqtt._client.publish.assert_not_called()

    async def test_raw_gcode_names_no_filament_and_passes_the_door(self, committing_client, farm, db_session, tmp_path):
        from backend.app.models.library import LibraryFile

        path = tmp_path / "raw.gcode"
        path.write_text("G28\nG1 X10\n")
        raw = LibraryFile(filename=path.name, file_path=str(path), file_size=path.stat().st_size, file_type="gcode")
        db_session.add(raw)
        await db_session.commit()
        response = await committing_client.post(
            "/api/v1/queue/", json={"queue_id": farm.queue_id, "library_file_id": raw.id}, headers=farm.bob
        )
        assert response.status_code == 200, response.text


@pytest.fixture
def sessions(test_engine, monkeypatch):
    """The capture publishes in its own transaction: it needs the TEST session factory."""
    from backend.app.core import database

    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    # The dispatcher took its own name for it at import: the claim opens its session there.
    monkeypatch.setattr("backend.app.services.background_dispatch.async_session", factory)
    return factory


# --------------------------------------------------------------------------- #
# Work done later on a person's behalf (§6.2, §6.4)
# --------------------------------------------------------------------------- #


def _scheduler_on(db_session, monkeypatch):
    @asynccontextmanager
    async def session():
        yield db_session

    monkeypatch.setattr("backend.app.services.auto_queue_scheduler.async_session", session)


async def _tick(db_session) -> AutoQueueItem:
    from backend.app.services.auto_queue_scheduler import AutoQueueScheduler

    await AutoQueueScheduler().tick()
    db_session.expire_all()
    return (await db_session.execute(select(AutoQueueItem))).scalar_one()


class TestTheWorkDoneLater:
    async def test_the_router_waits_naming_the_filament_and_places_the_job_once_it_is_allowed(
        self, committing_client, farm, db_session, monkeypatch
    ):
        job = await _admin_job(committing_client, farm, auto=True)
        await _authored_by(db_session, AutoQueueItem, job, farm.bob_id)
        _scheduler_on(db_session, monkeypatch)
        waiting = await _tick(db_session)
        assert waiting.status == "pending"
        assert waiting.waiting_reason == "The job's author is not allowed to print with this filament. Filament: PLA."
        assert await _count(db_session, PrintQueueItem) == 0
        await _rules(committing_client, farm, restrict=False)
        await _tick(db_session)
        assert await _count(db_session, PrintQueueItem) == 1
        farm.mqtt._client.publish.assert_not_called()

    async def test_a_spool_the_author_may_not_use_waits_until_it_is_changed(
        self, committing_client, farm, db_session, monkeypatch
    ):
        await _rules(committing_client, farm, NO_GFL99)
        _tray(farm.mqtt, idx="GFL99")
        job = await _admin_job(committing_client, farm, auto=True)
        await _authored_by(db_session, AutoQueueItem, job, farm.bob_id)
        _scheduler_on(db_session, monkeypatch)
        waiting = await _tick(db_session)
        assert waiting.status == "pending"
        assert "not allowed for the job's author" in waiting.waiting_reason
        assert waiting.waiting_reason.endswith("Not allowed: PLA (GFL99).")
        _tray(farm.mqtt, idx="GFL00")
        await _tick(db_session)
        assert await _count(db_session, PrintQueueItem) == 1

    async def test_a_printer_queue_row_waits_for_its_author(self, committing_client, farm, db_session):
        from backend.app.services.filament_preflight import preflight_item
        from backend.app.services.filament_routing import RoutingDeferred

        row = await _admin_job(committing_client, farm)
        await _authored_by(db_session, PrintQueueItem, row, farm.bob_id)
        item = await db_session.get(PrintQueueItem, row)
        with pytest.raises(RoutingDeferred, match="filament_not_allowed"):
            await preflight_item(db_session, item, farm.printer_id)
        await _rules(committing_client, farm, restrict=False)
        db_session.expire_all()
        item = await db_session.get(PrintQueueItem, row)
        assert await preflight_item(db_session, item, farm.printer_id) is not None

    @pytest.mark.parametrize(
        ("mapping", "use_ams", "waits"),
        [
            ([254], True, True),  # the row names the external spool: it is what will print
            (None, False, True),  # the AMS is off: the external spool feeds it
            (None, True, False),  # a single-nozzle printer printing from the AMS never reaches the holder
            ([0], True, False),  # a mapped tray that is not there is nothing to judge
        ],
    )
    async def test_raw_gcode_waits_for_a_spool_the_printer_could_take(self, farm, db_session, mapping, use_ams, waits):
        from backend.app.services.filament_preflight import _raw_gcode_scope_check
        from backend.app.services.filament_routing import RoutingDeferred
        from backend.app.services.printer_manager import printer_manager

        item = SimpleNamespace(
            created_by_id=farm.bob_id, ams_mapping=json.dumps(mapping) if mapping else None, use_ams=use_ams
        )
        snapshot = printer_manager.get_feed_snapshot(farm.printer_id)
        if waits:
            with pytest.raises(RoutingDeferred, match="unlisted_source_not_allowed"):
                await _raw_gcode_scope_check(db_session, item, snapshot)
        else:
            await _raw_gcode_scope_check(db_session, item, snapshot)

    async def test_a_calibration_is_outside_the_rule(self, committing_client, farm, db_session):
        from backend.app.services.filament_preflight import preflight_item

        row = await _admin_job(committing_client, farm)
        await _authored_by(db_session, PrintQueueItem, row, farm.bob_id)
        item = await db_session.get(PrintQueueItem, row)
        with db_session.no_autoflush:
            item.is_calibration = True
            item.calibration_session_id = 1
            assert await preflight_item(db_session, item, farm.printer_id) is None

    async def test_a_deleted_limited_authors_jobs_wait_for_an_administrator_in_both_queues(
        self, committing_client, farm, db_session
    ):
        from backend.app.models.printer_queue import PrinterQueue

        row = await _admin_job(committing_client, farm)
        job = await _admin_job(committing_client, farm, auto=True)
        await _authored_by(db_session, PrintQueueItem, row, farm.bob_id)
        await _authored_by(db_session, AutoQueueItem, job, farm.bob_id)
        response = await committing_client.delete(f"/api/v1/users/{farm.bob_id}")
        assert response.status_code == 204, response.text
        db_session.expire_all()
        for model, row_id in ((PrintQueueItem, row), (AutoQueueItem, job)):
            held = await db_session.get(model, row_id)
            assert (held.manual_start, held.created_by_id, held.status) == (True, None, "pending"), model.__name__
        # The printer's queue goes on: only the departing author's rows wait.
        assert (await db_session.get(PrinterQueue, farm.queue_id)).is_paused is False

    async def test_c03_a_deletion_racing_a_claim_of_the_same_lane_neither_hangs_nor_fails(
        self, committing_client, farm, db_session, test_engine
    ):
        """The lane comes first: the deletion waits for the lane, never holds SQLite's writer meanwhile."""
        from backend.app.services.queue_ops import claim_lanes

        row = await _admin_job(committing_client, farm)
        await _authored_by(db_session, PrintQueueItem, row, farm.bob_id)
        factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
        holding = asyncio.Event()

        async def a_claim() -> None:
            async with factory() as other, claim_lanes(other, [farm.queue_id]):
                await other.execute(update(PrintQueueItem).where(PrintQueueItem.id == row).values(position=1))
                holding.set()
                await asyncio.sleep(0.3)
                await other.commit()

        claim = asyncio.create_task(a_claim())
        await asyncio.wait_for(holding.wait(), 10)
        response = await asyncio.wait_for(committing_client.delete(f"/api/v1/users/{farm.bob_id}"), 30)
        await asyncio.wait_for(claim, 30)
        assert response.status_code == 204, response.text
        db_session.expire_all()
        assert (await db_session.get(PrintQueueItem, row)).manual_start is True


async def test_c01_the_companions_of_a_rebalanced_job_are_its_authors(
    committing_client, db_session, printer_factory, tmp_path
):
    """The copies are the same job: the author's printers and filaments go on judging them,
    never the person who pressed «rebalance» and never nobody."""
    from backend.app.core.auth import get_password_hash
    from backend.tests.integration.test_auto_queue_scheduler import _patch_printer_manager, rebalance_farm
    from backend.tests.integration.test_orders_api import _the_dialogs_saved_preference

    farm = await rebalance_farm(db_session, printer_factory, tmp_path)
    author = User(username="carol", password_hash=get_password_hash(PASSWORD), role="user", is_active=True)
    db_session.add(author)
    await db_session.flush()
    farm.item.created_by_id = author.id
    author_id = author.id
    await db_session.commit()
    await _the_dialogs_saved_preference(db_session, printer_model="A1MINI")
    p_elig, p_sched = _patch_printer_manager({farm.p1s.id, farm.mini.id})
    with p_elig, p_sched:
        response = await committing_client.post(f"/api/v1/projects/{farm.project.id}/lines/{farm.line.id}/rebalance")
    assert response.status_code == 200, response.text
    assert (response.json()["converted"], response.json()["created"]) == (1, 2), response.json()
    db_session.expire_all()
    rows = (await db_session.execute(select(AutoQueueItem).where(AutoQueueItem.status == "pending"))).scalars().all()
    assert len(rows) == 3
    assert {row.created_by_id for row in rows} == {author_id}


# --------------------------------------------------------------------------- #
# What the print dialog is told (§6.5)
# --------------------------------------------------------------------------- #


class TestTheDialog:
    async def test_the_plate_is_refused_for_the_asker_whatever_the_printer_holds(self, committing_client, farm):
        targets = {"library_file_id": farm.source_id, "targets": [{"printer_id": farm.printer_id, "plate_id": 15}]}
        mine = await committing_client.post(
            "/api/v1/auto-queue/printer-routing-preview", json=targets, headers=farm.bob
        )
        assert mine.status_code == 200, mine.text
        assert mine.json()["targets"][0]["filament_refusal"]["code"] == "filament_not_allowed"
        admins = await committing_client.post("/api/v1/auto-queue/printer-routing-preview", json=targets)
        assert admins.json()["targets"][0].get("filament_refusal") is None
        plates = await committing_client.post(
            "/api/v1/auto-queue/routing-preview",
            json={"library_file_id": farm.source_id, "plate_ids": [15]},
            headers=farm.bob,
        )
        assert plates.status_code == 200, plates.text
        assert plates.json()["plates"][0]["filament_refusal"]["code"] == "filament_not_allowed"

    async def test_a_tray_the_asker_may_not_use_is_named_and_the_wait_stays_an_option(self, committing_client, farm):
        await _rules(committing_client, farm, NO_GFL99)
        _tray(farm.mqtt, idx="GFL99")
        targets = {"library_file_id": farm.source_id, "targets": [{"printer_id": farm.printer_id, "plate_id": 15}]}
        response = await committing_client.post(
            "/api/v1/auto-queue/printer-routing-preview", json=targets, headers=farm.bob
        )
        target = response.json()["targets"][0]
        assert target.get("filament_refusal") is None
        assert (target["status"], target["reason"]["code"]) == ("incompatible", "source_not_allowed")
        assert target["blocked_sources"] == [254]


# --------------------------------------------------------------------------- #
# The reader's language (owner, 2026-12-12)
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def _system_language(db: AsyncSession, lang: str):
    """The system language, in the database and the warm cache alike (a request may refresh the cache)."""
    from backend.app.i18n import set_language_cache
    from backend.app.models.settings import Settings

    row = await db.scalar(select(Settings).where(Settings.key == "language"))
    previous = row.value if row else None
    if row:
        row.value = lang
    else:
        db.add(Settings(key="language", value=lang))
    await db.commit()
    set_language_cache(lang)
    try:
        yield
    finally:
        row = await db.scalar(select(Settings).where(Settings.key == "language"))
        if previous is None:
            await db.delete(row)
        else:
            row.value = previous
        await db.commit()
        set_language_cache(previous or "en")


class TestTheReadersLanguage:
    """A refusal and the dialog's preview are in the language the person chose in BamDude, else the system's."""

    async def test_a_refusal_and_the_preview_follow_the_persons_choice(self, committing_client, farm):
        from backend.app.i18n.filament_routing import sentence

        uk = {**farm.bob, "X-BamDude-Language": "uk"}
        refused = _refusal(
            await committing_client.post("/api/v1/auto-queue/", json={"library_file_id": farm.source_id}, headers=uk)
        )
        assert refused["message"] == sentence("filament_not_allowed", refused["params"], "uk")
        assert refused["message"] != sentence("filament_not_allowed", refused["params"], "en")
        targets = {"library_file_id": farm.source_id, "targets": [{"printer_id": farm.printer_id, "plate_id": 15}]}
        preview = await committing_client.post("/api/v1/auto-queue/printer-routing-preview", json=targets, headers=uk)
        shown = preview.json()["targets"][0]["filament_refusal"]
        assert shown["message"] == sentence("filament_not_allowed", shown["params"], "uk")
        plates = await committing_client.post(
            "/api/v1/auto-queue/routing-preview",
            json={"library_file_id": farm.source_id, "plate_ids": [15]},
            headers=uk,
        )
        shown = plates.json()["plates"][0]["filament_refusal"]
        assert shown["message"] == sentence("filament_not_allowed", shown["params"], "uk")

    async def test_english_chosen_on_a_ukrainian_system_and_no_choice_at_all(self, committing_client, farm, db_session):
        from backend.app.i18n.filament_routing import sentence

        body = {"queue_id": farm.queue_id, "library_file_id": farm.source_id}
        async with _system_language(db_session, "uk"):
            chosen = _refusal(
                await committing_client.post(
                    "/api/v1/queue/", json=body, headers={**farm.bob, "X-BamDude-Language": "en"}
                )
            )
            assert chosen["message"] == sentence("filament_not_allowed", chosen["params"], "en")
            system = _refusal(await committing_client.post("/api/v1/queue/", json=body, headers=farm.bob))
            assert system["message"] == sentence("filament_not_allowed", system["params"], "uk")

    async def test_assign_now_refuses_in_the_readers_language_and_the_row_keeps_the_systems(
        self, committing_client, farm, db_session
    ):
        """Assign now's 409 answers the one person who pressed it; the row's reason is read by everyone."""
        job = await _admin_job(committing_client, farm, auto=True)
        await _authored_by(db_session, AutoQueueItem, job, farm.bob_id)

        refused = await committing_client.post(
            f"/api/v1/auto-queue/{job}/assign-now", headers={"X-BamDude-Language": "uk"}
        )

        assert refused.status_code == 409, refused.text
        spoken = refused.json()["detail"]
        assert "PLA" in spoken and CYRILLIC.search(spoken), spoken
        stored = await db_session.scalar(select(AutoQueueItem.waiting_reason).where(AutoQueueItem.id == job))
        assert "PLA" in stored and not CYRILLIC.search(stored), stored
        unchosen = await committing_client.post(f"/api/v1/auto-queue/{job}/assign-now")
        assert unchosen.status_code == 409, unchosen.text
        assert unchosen.json()["detail"] == stored
