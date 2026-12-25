"""An RFID spool on an H3C's external input belongs to the inventory (upstream #3992).

A spool in an AMS 3H dryer slot that feeds its hotend through the bypass inlet is
reported on that hotend's external input (``vt_tray``), tag and all, while the AMS slot
reads empty. The RFID passes walked the AMS units only, so the spool was never added, in
either inventory. Tagged external inputs are part of every reader of tags now: both passes,
both Sync buttons and the doors that answer the "unknown spool" question. They are stored
as every external assignment is, ``(255, index)`` -- input 248 is index 3.

An external spool without a tag stays out of all of them, as before.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from backend.app import main as main_module
from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
from backend.app.services import tag_preset
from backend.app.services.spool_tag_matcher import external_unit, tagged_external_units
from backend.app.services.spoolman import SpoolmanClient

TAG_UID = "F42E6B1300000100"
TRAY_UUID = "D12E0283D40842A0AF4D9587853922AF"


def _vt(vt_id: str, **kwargs) -> dict:
    """An empty external input as the H3C reports it, with ``kwargs`` on top."""
    return {
        "id": vt_id,
        "tray_type": "",
        "tag_uid": "0" * 16,
        "tray_uuid": "0" * 32,
        "remain": -1,
        "tray_color": "00000000",
        **kwargs,
    }


# The report's TPU 75A on input 248, the dryer slot 8 (index 7) of AMS 3H 32 empty.
TPU_ON_248 = _vt(
    "248",
    tray_type="TPU",
    tray_sub_brands="TPU 75A (2.85mm)",
    tray_info_idx="GFU06",
    tag_uid=TAG_UID,
    tray_uuid=TRAY_UUID,
    tray_color="E4002BFF",
    remain=98,
)
REPORT_VT = [_vt("247"), TPU_ON_248, *(_vt(str(i)) for i in range(249, 256))]
EMPTY_VT = [_vt(str(i)) for i in range(247, 256)]
REPORT_AMS = [{"id": 32, "tray": [{"id": 7, "tray_type": "", "state": 9}]}]

# An X1C's external spool: filament set by hand, no tag.
UNTAGGED_VT = [_vt("254", tray_type="PLA", tray_color="FFFFFFFF", tray_info_idx="GFA00")]


def _status(vt_tray, *, state: str = "IDLE") -> SimpleNamespace:
    return SimpleNamespace(
        raw_data={"ams": {"ams": REPORT_AMS}, "vt_tray": vt_tray},
        state=state,
        connected=True,
        layer_num=0,
        tray_now=255,
    )


class TestTheUnitTheReadersWalk:
    def test_the_reports_input_is_one_external_unit(self):
        units = tagged_external_units({"vt_tray": REPORT_VT})
        assert [u["id"] for u in units] == [255]
        assert [(t["id"], t["tag_uid"]) for t in units[0]["tray"]] == [(3, TAG_UID)]

    def test_inputs_without_a_tag_stay_out(self):
        assert tagged_external_units({"vt_tray": UNTAGGED_VT}) == []
        assert tagged_external_units({"vt_tray": EMPTY_VT}) == []

    def test_a_tag_left_on_an_input_without_filament_is_no_spool(self):
        assert tagged_external_units({"vt_tray": [_vt("248", tag_uid=TAG_UID, tray_uuid=TRAY_UUID)]}) == []

    def test_every_input_has_its_stored_index(self):
        assert [t["id"] for t in external_unit({"vt_tray": EMPTY_VT})["tray"]] == [2, 3, 4, 5, 6, 7, 8, 0, 1]

    def test_the_report_itself_is_left_alone(self):
        tagged_external_units({"vt_tray": REPORT_VT})
        assert TPU_ON_248["id"] == "248"

    def test_a_single_holder_reported_as_an_object_is_read(self):
        units = tagged_external_units({"vt_tray": {**TPU_ON_248, "id": "254"}})
        assert [t["id"] for t in units[0]["tray"]] == [0]

    @pytest.mark.parametrize("raw", [None, {}, {"vt_tray": None}, {"vt_tray": []}, {"vt_tray": [{"id": "x"}, 7]}])
    def test_nothing_readable_is_nothing(self, raw):
        assert external_unit(raw)["tray"] == []
        assert tagged_external_units(raw) == []


@pytest.fixture
def main_db(monkeypatch, db_session):
    @asynccontextmanager
    async def _session_ctx():
        yield db_session

    monkeypatch.setattr("backend.app.main.async_session", _session_ctx)


async def _pass(printer_id: int, vt_tray, *, auto_assign=None) -> tuple[list[dict], AsyncMock]:
    """One AMS pass; the slot publish of ``auto_assign_spool`` is stubbed (it opens a session of its own)."""
    auto_assign = auto_assign or AsyncMock()
    with (
        patch("backend.app.services.ams_backup_compatibility_apply.rebuild_once", new=AsyncMock()),
        patch("backend.app.services.spool_tag_matcher.auto_assign_spool", new=auto_assign),
        patch("backend.app.services.tag_preset.apply_internal_spool_preset", new=AsyncMock()),
        patch.object(main_module.printer_manager, "get_status", return_value=_status(vt_tray)),
        patch.object(main_module.ws_manager, "send_printer_status", new=AsyncMock()),
        patch.object(main_module.ws_manager, "broadcast", new=AsyncMock()) as broadcast,
        patch.object(main_module.mqtt_relay, "on_ams_change", new=AsyncMock()),
    ):
        await main_module.on_ams_change(printer_id, REPORT_AMS)
    return [c.args[0] for c in broadcast.await_args_list], auto_assign


async def _setting(db, key: str, value: str) -> None:
    db.add(Settings(key=key, value=value))
    await db.commit()


@pytest.mark.asyncio
@pytest.mark.integration
class TestBuiltInInventory:
    async def test_the_reports_spool_is_added_on_its_external_input(self, db_session, printer_factory, main_db):
        printer = await printer_factory(model="H3C")

        _sent, auto_assign = await _pass(printer.id, REPORT_VT)

        spools = (await db_session.execute(select(Spool))).scalars().all()
        assert [(s.material, s.tag_uid, s.data_origin) for s in spools] == [("TPU", TAG_UID, "rfid_auto")]
        auto_assign.assert_awaited_once()
        assert auto_assign.await_args.args[:3] == (printer.id, 255, 3)
        # The slot's fingerprint comes from the input's own report: no AMS unit holds this tray.
        assert auto_assign.await_args.kwargs["live_tray"]["tag_uid"] == TAG_UID

    async def test_an_untagged_external_spool_adds_nothing(self, db_session, printer_factory, main_db):
        printer = await printer_factory()

        sent, auto_assign = await _pass(printer.id, UNTAGGED_VT)

        assert (await db_session.execute(select(Spool))).scalars().all() == []
        auto_assign.assert_not_awaited()
        assert not any(m.get("type") == "unknown_tag" for m in sent)

    async def test_the_question_names_the_input_and_comes_back_with_the_spool(
        self, db_session, printer_factory, main_db
    ):
        """Auto-add off: asked once, and again when the spool was taken off and fed again."""
        printer = await printer_factory(model="H3C")
        await _setting(db_session, "auto_add_unknown_rfid", "false")

        first, _ = await _pass(printer.id, REPORT_VT)
        repeat, _ = await _pass(printer.id, REPORT_VT)
        await _pass(printer.id, EMPTY_VT)
        again, _ = await _pass(printer.id, REPORT_VT)

        asked = [[(m["ams_id"], m["tray_id"]) for m in s if m.get("type") == "unknown_tag"] for s in (first, again)]
        assert asked == [[(255, 3)], [(255, 3)]]
        assert not any(m.get("type") == "unknown_tag" for m in repeat)

    async def test_an_emptied_input_starts_a_new_load_for_the_preset(self, db_session, printer_factory, main_db):
        """The preset-over-tag check reads "empty since" from the same report as for an AMS slot."""
        printer = await printer_factory(model="H3C")
        slot = (printer.id, 255, 3)
        tag_preset._seen[slot] = tag_preset._Seen("GFU06", TRAY_UUID)
        try:
            await _pass(printer.id, EMPTY_VT)
            assert tag_preset._seen[slot].tray_info_idx == ""
        finally:
            for key in [k for k in tag_preset._seen if k[0] == printer.id]:
                tag_preset._seen.pop(key)


def _client(answer) -> SpoolmanClient:
    client = SpoolmanClient("http://spoolman.test")
    client.health_check = AsyncMock(return_value=True)
    client.get_spools = AsyncMock(return_value=[])
    client.get_all_spools = AsyncMock(return_value=[])
    client.sync_ams_tray = AsyncMock(return_value=answer)
    client.clear_location_for_removed_spools = AsyncMock(return_value=0)
    return client


def _synced(client) -> list[tuple[int, int, str]]:
    return [(t.ams_id, t.tray_id, t.tag_uid) for t in (call.args[0] for call in client.sync_ams_tray.await_args_list)]


async def _ledger(db) -> list[tuple[int, int, int]]:
    rows = await db.execute(
        select(
            SpoolmanSlotAssignment.ams_id, SpoolmanSlotAssignment.tray_id, SpoolmanSlotAssignment.spoolman_spool_id
        ).execution_options(populate_existing=True)
    )
    return sorted(tuple(row) for row in rows.all())


@pytest.fixture
async def spoolman_on(db_session):
    await _setting(db_session, "spoolman_enabled", "true")
    await _setting(db_session, "spoolman_url", "http://spoolman.test")


@pytest.mark.asyncio
@pytest.mark.integration
class TestSpoolman:
    async def test_the_pass_syncs_the_spool_on_its_external_input(
        self, db_session, printer_factory, main_db, spoolman_on
    ):
        printer = await printer_factory(model="H3C")
        client = _client({"id": 4242, "extra": {}})

        with patch("backend.app.main.get_spoolman_client", AsyncMock(return_value=client)):
            await _pass(printer.id, REPORT_VT)

        assert _synced(client) == [(255, 3, TAG_UID)]
        # And the spool is on the printer for the pass that clears stale locations.
        assert TRAY_UUID in str(client.clear_location_for_removed_spools.await_args)

    async def test_the_pass_leaves_an_untagged_external_spool_alone(
        self, db_session, printer_factory, main_db, spoolman_on
    ):
        printer = await printer_factory()
        client = _client(None)

        with patch("backend.app.main.get_spoolman_client", AsyncMock(return_value=client)):
            await _pass(printer.id, UNTAGGED_VT)

        client.sync_ams_tray.assert_not_awaited()

    @pytest.mark.parametrize("path", ["/api/v1/spoolman/sync/{id}", "/api/v1/spoolman/sync-all"])
    async def test_both_sync_buttons_bind_the_external_input(
        self, async_client, db_session, printer_factory, spoolman_on, path
    ):
        printer = await printer_factory(model="H3C")
        client = _client({"id": 4242, "extra": {}})

        response = await self._sync(async_client, path.format(id=printer.id), client, REPORT_VT)

        assert response["errors"] == []
        assert _synced(client) == [(255, 3, TAG_UID)]
        assert await _ledger(db_session) == [(255, 3, 4242)]

    @pytest.mark.parametrize("path", ["/api/v1/spoolman/sync/{id}", "/api/v1/spoolman/sync-all"])
    @pytest.mark.parametrize("vt_tray", [UNTAGGED_VT, [_vt("254")]], ids=["set by hand", "reads nothing"])
    async def test_a_hand_assigned_external_spool_is_not_the_sync_buttons_business(
        self, async_client, db_session, printer_factory, spoolman_on, path, vt_tray
    ):
        printer = await printer_factory()
        db_session.add(SpoolmanSlotAssignment(printer_id=printer.id, ams_id=255, tray_id=0, spoolman_spool_id=7))
        await db_session.commit()
        client = _client(None)

        response = await self._sync(async_client, path.format(id=printer.id), client, vt_tray)

        client.sync_ams_tray.assert_not_awaited()
        assert response["skipped"] == []
        assert await _ledger(db_session) == [(255, 0, 7)]

    @pytest.mark.parametrize("path", ["/api/v1/spoolman/sync/{id}", "/api/v1/spoolman/sync-all"])
    async def test_a_skipped_input_is_named_as_the_printer_names_it(
        self, async_client, db_session, printer_factory, spoolman_on, path
    ):
        printer = await printer_factory(model="H3C")
        await _setting(db_session, "auto_add_unknown_rfid", "false")

        response = await self._sync(async_client, path.format(id=printer.id), _client(None), REPORT_VT)

        assert response["errors"] == []
        assert [(s["code"], s["location"].endswith("Ext-8")) for s in response["skipped"]] == [("auto_add_off", True)]

    async def test_the_question_is_answered_for_the_external_input(
        self, async_client, db_session, printer_factory, spoolman_on
    ):
        printer = await printer_factory(model="H3C")
        client = _client({"id": 4242, "extra": {}})

        with (
            patch("backend.app.api.routes.spoolman.get_spoolman_client", AsyncMock(return_value=client)),
            patch("backend.app.api.routes.spoolman.printer_manager") as pm,
        ):
            pm.get_status.return_value = _status(REPORT_VT)
            response = await async_client.post(
                "/api/v1/spoolman/spools/from-slot", json={"printer_id": printer.id, "ams_id": 255, "tray_id": 3}
            )

        assert response.status_code == 200, response.text
        assert _synced(client) == [(255, 3, TAG_UID)]
        assert await _ledger(db_session) == [(255, 3, 4242)]

    @staticmethod
    async def _sync(async_client, path: str, client, vt_tray) -> dict:
        with (
            patch("backend.app.api.routes.spoolman.get_spoolman_client", AsyncMock(return_value=client)),
            patch("backend.app.api.routes.spoolman.printer_manager") as pm,
        ):
            pm.get_status.return_value = _status(vt_tray)
            response = await async_client.post(path)
        assert response.status_code == 200, response.text
        return response.json()


@pytest.mark.asyncio
@pytest.mark.integration
class TestTheBuiltInDoors:
    """The answers to the question: add the spool, or link the tag to one already there."""

    @staticmethod
    def _printer(vt_tray):
        """``ensure_fresh_connection`` opens a session of its own: on this suite's one connection it would
        roll the request's write back."""
        base = "backend.app.services.printer_manager.printer_manager"
        return (
            patch(f"{base}.get_status", return_value=_status(vt_tray)),
            patch(f"{base}.ensure_fresh_connection", AsyncMock()),
            patch(f"{base}.get_client", return_value=MagicMock()),
        )

    async def _post(self, async_client, vt_tray, method: str, path: str, body: dict):
        status, fresh, client = self._printer(vt_tray)
        with status, fresh, client:
            return await async_client.request(method, f"/api/v1/inventory{path}", json=body)

    async def _rows(self, db):
        rows = await db.execute(select(SpoolAssignment).execution_options(populate_existing=True))
        return [(r.ams_id, r.tray_id, r.fingerprint_type, r.fingerprint_color) for r in rows.scalars().all()]

    async def test_the_spool_is_added_from_the_input(self, async_client, db_session, printer_factory):
        printer = await printer_factory(model="H3C")
        slot = {"printer_id": printer.id, "ams_id": 255, "tray_id": 3}

        response = await self._post(
            async_client, REPORT_VT, "POST", "/spools/from-slot", {**slot, "tag_uid": TAG_UID, "tray_uuid": TRAY_UUID}
        )

        assert response.status_code == 200, response.text
        assert response.json()["tag_uid"] == TAG_UID
        assert await self._rows(db_session) == [(255, 3, "TPU", "E4002BFF")]

    async def test_the_tag_is_linked_to_a_spool_already_there(self, async_client, db_session, printer_factory):
        printer = await printer_factory(model="H3C")
        spool = Spool(material="TPU", rgba="E4002BFF", label_weight=1000, core_weight=250, weight_used=0)
        db_session.add(spool)
        await db_session.commit()

        response = await self._post(
            async_client,
            REPORT_VT,
            "PATCH",
            f"/spools/{spool.id}/link-tag",
            {"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, "printer_id": printer.id, "ams_id": 255, "tray_id": 3},
        )

        assert response.status_code == 200, response.text
        assert await self._rows(db_session) == [(255, 3, "TPU", "E4002BFF")]

    async def test_the_weight_button_reads_the_input_as_the_automatic_sync_does(
        self, async_client, db_session, printer_factory
    ):
        printer = await printer_factory(model="H3C")
        tag = {"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID}
        spool = Spool(material="TPU", rgba="E4002BFF", label_weight=1000, core_weight=250, weight_used=0, **tag)
        db_session.add(spool)
        await db_session.commit()
        db_session.add(SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=255, tray_id=3))
        await db_session.commit()

        response = await self._post(async_client, REPORT_VT, "POST", "/sync-ams-weights", {})

        assert response.status_code == 200, response.text
        assert (response.json()["synced"], response.json()["skipped"]) == (1, 0)
        await db_session.refresh(spool)
        assert spool.weight_used == 20  # remain 98 % of 1000 g

    async def test_an_input_emptied_since_the_question_is_refused(self, async_client, db_session, printer_factory):
        printer = await printer_factory(model="H3C")
        slot = {"printer_id": printer.id, "ams_id": 255, "tray_id": 3}

        response = await self._post(
            async_client, EMPTY_VT, "POST", "/spools/from-slot", {**slot, "tag_uid": TAG_UID, "tray_uuid": TRAY_UUID}
        )

        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "tag_changed"
        assert await self._rows(db_session) == []
