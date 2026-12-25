"""Choosing and moving the spool an AMS RFID tag belongs to, in built-in inventory (upstream #3658).

Three pieces:

- the AMS handler asks which spool a tag is when the matching untagged spools
  differ, instead of linking the oldest, whatever the auto-add setting says;
- ``PATCH /inventory/spools/{id}/link-tag`` with the slot assigns the spool
  there the way an RFID match does (``auto_assign_spool``), in one transaction
  with the tag;
- with ``move`` it takes the tag from the spool that carries it instead of
  refusing with 409. That spool keeps the usage it was charged.

Ours beside upstream: an external holder that reports no tag has no reader (422), the add from a
slot is idempotent for the slot's own spool, and a slot feeding a print keeps
its spool (409 ``spool_feeds_print``).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app import main as main_module
from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.services import live_projection, usage_tracker
from backend.app.services.live_projection import Entitlements

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/inventory"
TAG_UID = "AABBCCDD11223344"
OTHER_SIDE_UID = "5566778899AABBCC"
# Version-4 UUIDs: a tray UUID no Bambu tag can carry is dropped at the door (upstream 12e543b1b).
TRAY_UUID = "AABBCCDDEEFF4011AABBCCDDEEFF0011"
STALE_UUID = "E1E1E1E1E1E141E1A1E1E1E1E1E1E1E1"


def _tray(tray_uuid: str = TRAY_UUID, tag_uid: str = TAG_UID, tray_id: int = 0) -> dict:
    return {
        "id": tray_id,
        "tray_type": "PETG",
        "tray_sub_brands": "PETG HF",
        "tray_color": "179CB0FF",
        "tray_info_idx": "GFG00",
        "tray_uuid": tray_uuid,
        "tag_uid": tag_uid,
        "remain": 40,
    }


def _status(raw_data: dict | None = None, *, connected: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        raw_data=raw_data if raw_data is not None else {"ams": {"ams": [{"id": 0, "tray": [_tray()]}]}},
        state="IDLE",
        connected=connected,
        layer_num=0,
        tray_now=255,
    )


@contextmanager
def _printer(status: SimpleNamespace | None = None):
    """The printer as the doors read it. ``ensure_fresh_connection`` opens a session of its own, and in this
    suite every session shares one connection: closing it would roll the request's write back."""
    client = MagicMock()
    with (
        patch("backend.app.services.printer_manager.printer_manager.get_status", return_value=status or _status()),
        patch("backend.app.services.printer_manager.printer_manager.ensure_fresh_connection", AsyncMock()),
        patch("backend.app.services.printer_manager.printer_manager.get_client", return_value=client),
    ):
        yield client


async def _spool(db_session, **kwargs) -> Spool:
    values = {
        "material": "PETG",
        "subtype": "HF",
        "rgba": "179CB0FF",
        "brand": "Bambu Lab",
        "label_weight": 1000,
        "core_weight": 250,
        "weight_used": 0,
    }
    values.update(kwargs)
    spool = Spool(**values)
    db_session.add(spool)
    await db_session.commit()
    await db_session.refresh(spool)
    return spool


async def _slot_rows(db_session) -> list[tuple[int, int, int, int]]:
    rows = await db_session.execute(
        select(SpoolAssignment.spool_id, SpoolAssignment.printer_id, SpoolAssignment.ams_id, SpoolAssignment.tray_id)
    )
    return sorted(tuple(r) for r in rows.all())


async def _reload(db_session, spool_id: int) -> Spool:
    result = await db_session.execute(
        select(Spool).where(Spool.id == spool_id).execution_options(populate_existing=True)
    )
    return result.scalar_one()


async def _all_spools(db_session) -> list[Spool]:
    result = await db_session.execute(select(Spool).execution_options(populate_existing=True))
    return list(result.scalars().all())


def _slot(printer_id: int, ams_id: int = 0, tray_id: int = 0) -> dict:
    return {"printer_id": printer_id, "ams_id": ams_id, "tray_id": tray_id}


class TestAmsHandlerAsks:
    @pytest.fixture(autouse=True)
    def _harness(self, monkeypatch, db_session):
        @asynccontextmanager
        async def _session_ctx():
            yield db_session

        monkeypatch.setattr("backend.app.main.async_session", _session_ctx)
        main_module._unknown_tag_last_broadcast.clear()
        yield
        main_module._unknown_tag_last_broadcast.clear()

    async def _run(self, printer_id: int):
        """Returns (broadcasts, auto_assign mock); ``auto_assign_spool`` stubbed as the AMS tests do."""
        status = SimpleNamespace(state="IDLE", raw_data={})
        with (
            patch("backend.app.services.ams_backup_compatibility_apply.rebuild_once", new=AsyncMock()),
            patch("backend.app.services.spool_tag_matcher.auto_assign_spool", new=AsyncMock()) as auto_assign,
            patch.object(main_module.printer_manager, "get_status", return_value=status),
            patch.object(main_module.ws_manager, "send_printer_status", new=AsyncMock()),
            patch.object(main_module.ws_manager, "broadcast", new=AsyncMock()) as broadcast,
            patch.object(main_module.mqtt_relay, "on_ams_change", new=AsyncMock()),
        ):
            await main_module.on_ams_change(printer_id, [{"id": 0, "tray": [_tray()]}])
        return [c.args[0] for c in broadcast.await_args_list], auto_assign

    @pytest.mark.parametrize("auto_add", ["true", "false", None])
    async def test_spools_that_differ_are_offered_not_guessed(self, db_session, printer_factory, auto_add):
        printer_id = (await printer_factory()).id
        if auto_add is not None:
            db_session.add(Settings(key="auto_add_unknown_rfid", value=auto_add))
            await db_session.commit()
        sealed_id = (await _spool(db_session)).id
        opened_id = (await _spool(db_session, weight_used=175, note="On the shelf")).id

        sent, auto_assign = await self._run(printer_id)

        auto_assign.assert_not_awaited()
        assert await _slot_rows(db_session) == []
        spools = await _all_spools(db_session)
        # Nothing linked, and auto-add made no third spool.
        assert len(spools) == 2
        assert all(s.tag_uid is None and s.tray_uuid is None for s in spools)
        prompts = [m for m in sent if m.get("type") == "unknown_tag"]
        assert len(prompts) == 1
        prompt = prompts[0]
        assert (prompt["printer_id"], prompt["ams_id"], prompt["tray_id"]) == (printer_id, 0, 0)
        assert prompt["candidate_spool_ids"] == [sealed_id, opened_id]
        assert prompt["tray_info_idx"] == "GFG00"

    async def test_identical_sealed_spools_are_still_linked(self, db_session, printer_factory):
        printer_id = (await printer_factory()).id
        first_id = (await _spool(db_session)).id
        await _spool(db_session)

        sent, auto_assign = await self._run(printer_id)

        assert not any(m.get("type") == "unknown_tag" for m in sent)
        auto_assign.assert_awaited_once()
        assert auto_assign.await_args.args[3].id == first_id
        linked = await _reload(db_session, first_id)
        assert linked.tray_uuid == TRAY_UUID
        assert linked.data_origin == "rfid_linked"


class TestAmsPassTakesTheTagWriteLock:
    """The AMS pass writes a tag under the manual doors' serialization, and decides again under it.

    Without it a person's Link of the same tag, committed between the pass's
    read and its write, left the tag on two spools (review r1 of G04, I1).
    """

    @pytest.fixture(autouse=True)
    def _harness(self, monkeypatch, db_session):
        @asynccontextmanager
        async def _session_ctx():
            yield db_session

        monkeypatch.setattr("backend.app.main.async_session", _session_ctx)
        main_module._unknown_tag_last_broadcast.clear()
        yield
        main_module._unknown_tag_last_broadcast.clear()

    async def _run(self, printer_id: int, person=None):
        """Runs the pass; ``person`` acts once, between the pass's first read of the candidates and its write."""
        from backend.app.services import spool_tag_matcher

        real_find = spool_tag_matcher.find_untagged_candidates
        real_lock = spool_tag_matcher.begin_tag_write
        acted = []
        locks = []

        async def find(db, tray):
            found = await real_find(db, tray)
            if person is not None and not acted:
                acted.append(True)
                await person()
            return found

        async def lock(db, table, row_id):
            locks.append((table.name, row_id))
            await real_lock(db, table, row_id)

        status = SimpleNamespace(state="IDLE", raw_data={})
        with (
            patch("backend.app.services.ams_backup_compatibility_apply.rebuild_once", new=AsyncMock()),
            patch("backend.app.services.spool_tag_matcher.auto_assign_spool", new=AsyncMock()) as auto_assign,
            patch("backend.app.services.spool_tag_matcher.find_untagged_candidates", new=find),
            patch("backend.app.services.spool_tag_matcher.begin_tag_write", new=lock),
            patch.object(main_module.printer_manager, "get_status", return_value=status),
            patch.object(main_module.ws_manager, "send_printer_status", new=AsyncMock()),
            patch.object(main_module.ws_manager, "broadcast", new=AsyncMock()) as broadcast,
            patch.object(main_module.mqtt_relay, "on_ams_change", new=AsyncMock()),
        ):
            await main_module.on_ams_change(printer_id, [{"id": 0, "tray": [_tray()]}])
        return [c.args[0] for c in broadcast.await_args_list], auto_assign, locks

    async def test_a_tag_a_person_linked_meanwhile_is_taken_not_doubled(self, db_session, printer_factory):
        printer_id = (await printer_factory()).id
        candidate_id = (await _spool(db_session)).id
        chosen_id = (await _spool(db_session, brand="Polymaker", note="The person's pick")).id

        async def person_links_it():
            chosen = await _reload(db_session, chosen_id)
            chosen.tag_uid, chosen.tray_uuid, chosen.data_origin = TAG_UID, TRAY_UUID, "rfid_linked"
            await db_session.commit()

        _sent, auto_assign, locks = await self._run(printer_id, person_links_it)

        assert locks == [("printers", printer_id)]
        auto_assign.assert_awaited_once()
        assert auto_assign.await_args.args[3].id == chosen_id
        holders = [s.id for s in await _all_spools(db_session) if s.tray_uuid == TRAY_UUID]
        assert holders == [chosen_id]
        assert (await _reload(db_session, candidate_id)).tag_uid is None

    async def test_a_candidate_tagged_meanwhile_is_not_overwritten(self, db_session, printer_factory):
        printer_id = (await printer_factory()).id
        candidate_id = (await _spool(db_session)).id

        async def person_tags_the_candidate():
            candidate = await _reload(db_session, candidate_id)
            candidate.tag_uid, candidate.tray_uuid = OTHER_SIDE_UID, STALE_UUID
            await db_session.commit()

        _sent, auto_assign, locks = await self._run(printer_id, person_tags_the_candidate)

        assert locks == [("printers", printer_id)]
        candidate = await _reload(db_session, candidate_id)
        assert (candidate.tag_uid, candidate.tray_uuid) == (OTHER_SIDE_UID, STALE_UUID)
        # Auto-add is on by default: the tag gets a spool of its own.
        auto_assign.assert_awaited_once()
        created = auto_assign.await_args.args[3]
        assert created.id != candidate_id
        assert created.tray_uuid == TRAY_UUID

    async def test_no_lock_where_nothing_is_written(self, db_session, printer_factory):
        printer_id = (await printer_factory()).id
        await _spool(db_session)
        await _spool(db_session, weight_used=175, note="On the shelf")

        sent, auto_assign, locks = await self._run(printer_id)

        assert locks == []
        auto_assign.assert_not_awaited()
        assert any(m.get("type") == "unknown_tag" for m in sent)

    async def test_the_doors_and_the_pass_share_one_rule(self):
        import inspect

        from backend.app.api.routes import inventory

        source = inspect.getsource(inventory._begin_tag_write)
        assert "spool_tag_matcher import begin_tag_write" in source
        assert "pg_advisory" not in inspect.getsource(inventory)


def _access(*permissions: str) -> Entitlements:
    return Entitlements(frozenset(permissions), None, 7, "account")


async def test_the_choice_reaches_an_inventory_reader_only():
    message = {
        "type": "unknown_tag",
        "printer_id": 3,
        "ams_id": 0,
        "tray_id": 1,
        "tag_uid": TAG_UID,
        "tray_uuid": TRAY_UUID,
        "candidate_spool_ids": [4, 9],
        "tray_info_idx": "GFG00",
    }
    event = live_projection.PreparedEvent(message)

    shaped = live_projection.shape(event, _access("inventory:read"))

    assert shaped["candidate_spool_ids"] == [4, 9]
    assert shaped["tray_info_idx"] == "GFG00"
    assert live_projection.shape(event, _access("websocket:connect")) is None


class TestLinkTagWithSlot:
    async def test_link_assigns_the_slot_through_the_rfid_path(
        self, async_client: AsyncClient, db_session, printer_factory
    ):
        printer = await printer_factory()
        opened = await _spool(db_session, weight_used=175)

        with _printer() as client:
            resp = await async_client.patch(
                f"{API}/spools/{opened.id}/link-tag",
                json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, **_slot(printer.id)},
            )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert (body["tag_uid"], body["tray_uuid"]) == (TAG_UID, TRAY_UUID)
        assert (body["tag_type"], body["data_origin"]) == ("bambulab", "rfid_linked")
        assert await _slot_rows(db_session) == [(opened.id, printer.id, 0, 0)]
        row = (await db_session.execute(select(SpoolAssignment))).scalar_one()
        assert (row.fingerprint_type, row.fingerprint_color) == ("PETG", "179CB0FF")
        # The RFID path sends no filament setting, which would drop the slot's RFID state.
        client.ams_set_filament_setting.assert_not_called()
        assert (await _reload(db_session, opened.id)).weight_used == 175

    async def test_part_of_a_slot_is_refused(self, async_client: AsyncClient, db_session):
        spool = await _spool(db_session)

        resp = await async_client.patch(f"{API}/spools/{spool.id}/link-tag", json={"tag_uid": TAG_UID, "printer_id": 1})

        assert resp.status_code == 422

    async def test_without_move_a_held_tag_is_still_refused(self, async_client: AsyncClient, db_session):
        holder = await _spool(db_session, tag_uid=TAG_UID, tray_uuid=TRAY_UUID)
        target = await _spool(db_session)

        resp = await async_client.patch(
            f"{API}/spools/{target.id}/link-tag", json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID}
        )

        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "tag_already_linked"
        assert resp.json()["detail"]["spool_id"] == holder.id

    async def test_move_takes_the_tag_and_the_slot_and_leaves_the_usage(
        self, async_client: AsyncClient, db_session, printer_factory
    ):
        printer = await printer_factory()
        # The sealed spool the matcher picked, charged 12 g before the mistake was seen.
        wrong = await _spool(
            db_session,
            tray_uuid=TRAY_UUID,
            tag_uid=TAG_UID,
            tag_type="bambulab",
            data_origin="rfid_linked",
            weight_used=12,
        )
        right = await _spool(db_session, weight_used=175)
        db_session.add(SpoolAssignment(spool_id=wrong.id, printer_id=printer.id, ams_id=0, tray_id=0))
        await db_session.commit()

        with _printer():
            resp = await async_client.patch(
                f"{API}/spools/{right.id}/link-tag",
                json={
                    "tag_uid": TAG_UID,
                    "tray_uuid": TRAY_UUID,
                    "move": True,
                    "source_spool_id": wrong.id,
                    **_slot(printer.id),
                },
            )

        assert resp.status_code == 200, resp.text
        old = await _reload(db_session, wrong.id)
        new = await _reload(db_session, right.id)
        assert (old.tag_uid, old.tray_uuid, old.tag_type, old.data_origin) == (None, None, None, None)
        assert old.weight_used == 12
        assert (new.tag_uid, new.tray_uuid, new.tag_type, new.data_origin) == (
            TAG_UID,
            TRAY_UUID,
            "bambulab",
            "rfid_linked",
        )
        assert new.weight_used == 175
        assert await _slot_rows(db_session) == [(right.id, printer.id, 0, 0)]

    async def test_move_clears_a_holder_found_by_the_other_half_of_the_tag(self, async_client: AsyncClient, db_session):
        """A Bambu spool has a tag on each side: one tray UUID, two tag UIDs."""
        holder = await _spool(db_session, tray_uuid=TRAY_UUID, tag_uid=OTHER_SIDE_UID, data_origin="rfid_linked")
        target = await _spool(db_session)

        resp = await async_client.patch(
            f"{API}/spools/{target.id}/link-tag",
            json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, "move": True, "source_spool_id": holder.id},
        )

        assert resp.status_code == 200, resp.text
        old = await _reload(db_session, holder.id)
        assert (old.tag_uid, old.tray_uuid) == (None, None)

    async def test_the_spools_other_slot_is_vacated(self, async_client: AsyncClient, db_session, printer_factory):
        """One spool, one slot: the link takes it out of the slot it sat in, in the same transaction."""
        printer, elsewhere = await printer_factory(), await printer_factory()
        target = await _spool(db_session)
        db_session.add(SpoolAssignment(spool_id=target.id, printer_id=elsewhere.id, ams_id=0, tray_id=2))
        await db_session.commit()

        with _printer():
            resp = await async_client.patch(
                f"{API}/spools/{target.id}/link-tag",
                json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, **_slot(printer.id)},
            )

        assert resp.status_code == 200, resp.text
        assert await _slot_rows(db_session) == [(target.id, printer.id, 0, 0)]

    async def test_an_answer_after_the_start_takes_the_print_from_the_slot(
        self, async_client: AsyncClient, db_session, printer_factory
    ):
        """While the question waits the slot has no spool and its print is charged to none; the person's
        answer is a live assignment made after the start, which the print's booking follows."""
        printer = await printer_factory()
        chosen = await _spool(db_session, weight_used=175)
        started = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)

        assert await usage_tracker._resolve_spool_id_for_tray(printer.id, 0, 0, db_session, {}, started) is None
        with _printer():
            resp = await async_client.patch(
                f"{API}/spools/{chosen.id}/link-tag",
                json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, **_slot(printer.id)},
            )
        assert resp.status_code == 200, resp.text

        assert await usage_tracker._resolve_spool_id_for_tray(printer.id, 0, 0, db_session, {}, started) == chosen.id


async def test_stale_choice_cannot_replace_a_tag_or_duplicate_a_spool(async_client, db_session, printer_factory):
    printer = await printer_factory()
    target = await _spool(db_session)
    slot = _slot(printer.id)
    route = f"{API}/spools/{target.id}/link-tag"
    with _printer():
        for action, url in [(async_client.patch, route), (async_client.post, f"{API}/spools/from-slot")]:
            response = await action(url, json={**slot, "tray_uuid": STALE_UUID})
            assert response.status_code == 409
            assert response.json()["detail"]["error"] == "tag_changed"
        linked = await async_client.patch(route, json={**slot, "tray_uuid": TRAY_UUID})
        assert linked.status_code == 200, linked.text
        # Ours: the add from the slot is idempotent for the slot's own spool (upstream answers 409).
        added = await async_client.post(f"{API}/spools/from-slot", json={**slot, "tray_uuid": TRAY_UUID})
        assert added.status_code == 200, added.text
        assert added.json()["id"] == target.id
    assert len(await _all_spools(db_session)) == 1


async def test_add_from_slot_with_another_spool_in_the_slot_is_refused(async_client, db_session, printer_factory):
    printer = await printer_factory()
    occupant = await _spool(db_session)
    db_session.add(SpoolAssignment(spool_id=occupant.id, printer_id=printer.id, ams_id=0, tray_id=0))
    await db_session.commit()

    with _printer():
        resp = await async_client.post(f"{API}/spools/from-slot", json={**_slot(printer.id), "tray_uuid": TRAY_UUID})

    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "slot_assignment_changed"
    assert [s.id for s in await _all_spools(db_session)] == [occupant.id]


async def test_shelf_move_requires_current_owner_and_preserves_entire_tag(async_client, db_session):
    uid = "04112233445566778899"
    source = await _spool(db_session, tag_uid=uid, tray_uuid=TRAY_UUID)
    target = await _spool(db_session)
    other = await _spool(db_session, tray_uuid=STALE_UUID)
    payload = {"source_spool_id": source.id, "move": True, "tag_uid": uid}

    async def move(spool):
        return await async_client.patch(f"{API}/spools/{spool.id}/link-tag", json=payload)

    refused = await move(other)
    assert refused.status_code == 409
    assert refused.json()["detail"]["error"] == "target_has_other_tag"
    moved = await move(target)
    assert moved.status_code == 200, moved.text
    assert (moved.json()["tag_uid"], moved.json()["tray_uuid"]) == (uid, TRAY_UUID)
    lost = await move(other)
    assert lost.status_code == 409
    assert lost.json()["detail"]["error"] == "source_spool_lost"
    assert (await _reload(db_session, other.id)).tray_uuid == STALE_UUID


async def test_slot_link_uses_live_preset_and_fingerprint(async_client, db_session, printer_factory):
    """An AMS HT (unit 128) reports its one tray in the unit list form."""
    printer = await printer_factory()
    target = await _spool(db_session)
    tray = {"id": 0, "tray_type": "PETG", "tray_color": "17A0BBFF", "tag_uid": TAG_UID, "tray_info_idx": "GFG00"}

    with _printer(_status({"ams": [{"id": 128, "tray": [tray]}]})):
        result = await async_client.patch(
            f"{API}/spools/{target.id}/link-tag", json={"tag_uid": TAG_UID, **_slot(printer.id, 128, 0)}
        )

    assert result.status_code == 200, result.text
    assert result.json()["tag_type"] == "bambulab"
    assignment = (await db_session.execute(select(SpoolAssignment))).scalar_one()
    assert (assignment.fingerprint_type, assignment.fingerprint_color) == ("PETG", "17A0BBFF")


async def test_the_external_holder_has_no_reader(async_client, db_session, printer_factory):
    """Ours: the external spool holder reads no tag (upstream links there). A direct rack's inlets do: #3992."""
    printer = await printer_factory()
    target = await _spool(db_session)
    vt = {"id": 254, "tray_type": "PETG", "tray_color": "17A0BBFF", "tag_uid": "0" * 16, "tray_info_idx": "GFG00"}

    with _printer(_status({"vt_tray": [vt]})):
        result = await async_client.patch(
            f"{API}/spools/{target.id}/link-tag", json={"tag_uid": TAG_UID, **_slot(printer.id, 255, 0)}
        )

    assert result.status_code == 422
    assert result.json()["detail"]["error"] == "slot_has_no_reader"
    assert await _slot_rows(db_session) == []


@pytest.mark.parametrize("door", ["link", "add"])
async def test_an_offline_printer_is_a_conflict_not_a_missing_one(async_client, db_session, printer_factory, door):
    printer = await printer_factory()
    target = await _spool(db_session)

    with _printer(_status(connected=False)):
        if door == "link":
            resp = await async_client.patch(
                f"{API}/spools/{target.id}/link-tag", json={"tag_uid": TAG_UID, **_slot(printer.id)}
            )
        else:
            resp = await async_client.post(f"{API}/spools/from-slot", json=_slot(printer.id))

    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "printer_offline"


async def test_concurrent_moves_have_one_winner(test_engine, db_session):
    from fastapi import HTTPException

    from backend.app.api.routes.inventory import LinkTagRequest, link_tag_to_spool

    source = await _spool(db_session, tag_uid=TAG_UID)
    targets = [await _spool(db_session), await _spool(db_session)]
    request = LinkTagRequest(tag_uid=TAG_UID, move=True, source_spool_id=source.id)
    gate = asyncio.Event()

    async def move(target):
        async with AsyncSession(test_engine, expire_on_commit=False) as db:
            await gate.wait()
            try:
                with patch("backend.app.api.routes.inventory.ws_manager.broadcast", AsyncMock()):
                    await link_tag_to_spool(target.id, request, db, None)
            except HTTPException as exc:
                return exc.status_code
            return 200

    tasks = [asyncio.create_task(move(target)) for target in targets]
    gate.set()
    assert sorted(await asyncio.gather(*tasks)) == [200, 409]
    holders = (await db_session.scalars(select(Spool.id).where(Spool.tag_uid == TAG_UID))).all()
    assert len(holders) == 1 and holders[0] in {target.id for target in targets}


async def test_validation_checks_spool_before_partial_slot(async_client, db_session):
    archived = await _spool(db_session, archived_at=datetime.now(timezone.utc))
    for spool_id, expected_status in [(archived.id, 400), (archived.id + 100, 404)]:
        result = await async_client.patch(f"{API}/spools/{spool_id}/link-tag", json={"ams_id": 0})
        assert result.status_code == expected_status


async def test_moving_a_uid_with_a_zero_uuid_preserves_other_spools(async_client, db_session):
    source = await _spool(
        db_session, tag_uid="AA:BB:CC:DD:11:22:33:44", tray_uuid="0" * 32, tag_type="ntag", data_origin="nfc_link"
    )
    duplicate = await _spool(db_session, tag_uid="aa-bb-cc-dd-11-22-33-44")
    unrelated = await _spool(db_session, tag_uid=OTHER_SIDE_UID, tray_uuid="0" * 32)
    target = await _spool(db_session)

    response = await async_client.patch(
        f"{API}/spools/{target.id}/link-tag",
        json={"source_spool_id": source.id, "move": True, "tag_uid": TAG_UID, "tray_uuid": "0" * 32},
    )

    assert response.status_code == 200, response.text
    moved = response.json()
    assert (moved["tag_uid"], moved["tray_uuid"], moved["tag_type"], moved["data_origin"]) == (
        TAG_UID,
        None,
        "ntag",
        "nfc_link",
    )
    assert (await _reload(db_session, source.id)).tag_uid is None
    assert (await _reload(db_session, duplicate.id)).tag_uid is None
    assert (await _reload(db_session, unrelated.id)).tag_uid == OTHER_SIDE_UID


class TestSlotSafeguards:
    """What a link or move must refuse, so a stale dialog or a limited caller
    cannot put a tag or a slot on the wrong spool."""

    async def test_a_key_outside_the_printer_is_refused(self, async_client, db_session, printer_factory):
        from backend.tests.integration.test_connector_camera import _headerless, _key

        allowed, other = await printer_factory(), await printer_factory()
        target = await _spool(db_session)
        raw = await _key(db_session, printer_ids=[allowed.id], can_manage_inventory=True)

        with _printer():
            async with _headerless(async_client) as client:
                resp = await client.patch(
                    f"{API}/spools/{target.id}/link-tag",
                    json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, **_slot(other.id)},
                    headers={"X-API-Key": raw},
                )

        assert resp.status_code == 403
        assert await _slot_rows(db_session) == []
        assert (await _reload(db_session, target.id)).tray_uuid is None

    async def test_a_slot_assigned_to_another_spool_since_is_refused(
        self, async_client: AsyncClient, db_session, printer_factory
    ):
        printer = await printer_factory()
        occupant = await _spool(db_session)
        target = await _spool(db_session, weight_used=175)
        db_session.add(SpoolAssignment(spool_id=occupant.id, printer_id=printer.id, ams_id=0, tray_id=0))
        await db_session.commit()

        with _printer():
            resp = await async_client.patch(
                f"{API}/spools/{target.id}/link-tag",
                json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, **_slot(printer.id)},
            )

        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "slot_assignment_changed"
        assert await _slot_rows(db_session) == [(occupant.id, printer.id, 0, 0)]
        assert (await _reload(db_session, target.id)).tray_uuid is None

    async def test_a_shelf_move_from_a_spool_in_a_slot_is_refused(
        self, async_client: AsyncClient, db_session, printer_factory
    ):
        printer = await printer_factory()
        source = await _spool(db_session, tag_uid=TAG_UID, tray_uuid=TRAY_UUID, data_origin="rfid_linked")
        target = await _spool(db_session)
        db_session.add(SpoolAssignment(spool_id=source.id, printer_id=printer.id, ams_id=0, tray_id=0))
        await db_session.commit()

        resp = await async_client.patch(
            f"{API}/spools/{target.id}/link-tag",
            json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, "move": True, "source_spool_id": source.id},
        )

        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "source_assigned"
        kept = await _reload(db_session, source.id)
        assert (kept.tag_uid, kept.tray_uuid) == (TAG_UID, TRAY_UUID)
        assert (await _reload(db_session, target.id)).tray_uuid is None

    async def test_add_from_slot_refuses_a_tag_a_shelf_spool_carries(
        self, async_client: AsyncClient, db_session, printer_factory
    ):
        printer = await printer_factory()
        holder = await _spool(db_session, tag_uid=TAG_UID, tray_uuid=TRAY_UUID, data_origin="rfid_linked")

        with _printer():
            resp = await async_client.post(f"{API}/spools/from-slot", json=_slot(printer.id))

        assert resp.status_code == 409
        assert resp.json()["detail"]["spool_id"] == holder.id
        assert [s.id for s in await _all_spools(db_session)] == [holder.id]
        assert await _slot_rows(db_session) == []

    async def test_a_slot_feeding_a_print_keeps_its_spool(self, async_client: AsyncClient, db_session, printer_factory):
        """Ours: the spool's other slot feeds a running print, so the whole link is refused before any write."""
        printer, printing = await printer_factory(), await printer_factory()
        target = await _spool(db_session)
        db_session.add(SpoolAssignment(spool_id=target.id, printer_id=printing.id, ams_id=0, tray_id=1))
        await db_session.commit()

        with (
            _printer(),
            patch(
                "backend.app.services.spool_single_slot.slot_feeds_running_print",
                side_effect=lambda printer_id, _ams, _tray: printer_id == printing.id,
            ),
        ):
            resp = await async_client.patch(
                f"{API}/spools/{target.id}/link-tag",
                json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, **_slot(printer.id)},
            )

        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "spool_feeds_print"
        assert await _slot_rows(db_session) == [(target.id, printing.id, 0, 1)]
        assert (await _reload(db_session, target.id)).tray_uuid is None
