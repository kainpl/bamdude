"""The two person's doors that put a spool's own preset over a Bambu tag's profile (C33; spec g03 §P).

- ``PATCH /inventory/spools/{id}/link-tag`` with a slot (N24): the tag linked in a slot
  is a load, so a spool with a preset of its own gets it, its K-profile with it;
- Re-read RFID (``printers._apply_tag_preset_after_refresh``): the tag's profile back on a
  slot that kept its spool. A Spoolman binding is confirmed first (m266) -- another spool,
  a gone one, an archived one or a slot reading another reel sends nothing, a row from
  before m266 adopts the stamp.

Neither sends into the slot a running print feeds from (consilium r7, R7-M2): on a
direct rack a re-read is not refused mid-print -- a tray loaded into a docked hotend
is fed as well (r8, R8-L1) -- and the link door admits such a slot. A load held so
is sent by the first report after the print (R8-L2).
"""

from __future__ import annotations

import copy
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
from backend.app.services import spoolman_spool_identity, tag_preset
from backend.app.services.printer_manager import printer_manager
from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/inventory"
TAG_UID = "AABBCCDD11223344"
# Version 4: a tray UUID no Bambu tag can carry is dropped at the door.
TRAY_UUID = "AABBCCDDEEFF4011AABBCCDDEEFF0011"
STAMP = "2026-09-01T10:00:00Z"


@pytest.fixture(autouse=True)
def _fresh_process():
    tag_preset._seen.clear()
    yield
    tag_preset._seen.clear()


def _tray(tray_id: int = 0) -> dict:
    return {
        "id": tray_id,
        "state": 11,
        "tray_type": "PETG",
        "tray_sub_brands": "PETG Basic",
        "tray_color": "FF0000FF",
        "tray_info_idx": "GFG00",
        "tray_uuid": TRAY_UUID,
        "tag_uid": TAG_UID,
        "remain": 40,
    }


def _status(state: str = "IDLE", tray_now: int = 255) -> SimpleNamespace:
    return SimpleNamespace(
        raw_data={"ams": {"ams": [{"id": 0, "tray": [_tray()]}]}},
        state=state,
        connected=True,
        layer_num=0,
        tray_now=tray_now,
        nozzles=[],
        ams_extruder_map={},
        support_user_preset=True,
        nozzle_volume_type="standard",
    )


@contextmanager
def _printer(status: SimpleNamespace):
    client = MagicMock()
    client.ams_set_filament_setting.return_value = True
    with (
        patch("backend.app.services.printer_manager.printer_manager.get_status", return_value=status),
        patch("backend.app.services.printer_manager.printer_manager.ensure_fresh_connection", AsyncMock()),
        patch("backend.app.services.printer_manager.printer_manager.get_client", return_value=client),
        patch("backend.app.services.printer_manager.printer_manager.get_model", return_value="P1S"),
        patch(
            "backend.app.services.calibration_service.apply_active_calibration_to_slot",
            new=AsyncMock(return_value=(False, None)),
        ),
        patch("backend.app.core.websocket.ws_manager.broadcast", new=AsyncMock()),
    ):
        yield client


def _sent_presets(client) -> list[str]:
    return [c.kwargs.get("tray_info_idx") for c in client.ams_set_filament_setting.call_args_list]


async def _spool(db_session, **kwargs) -> Spool:
    values = {"material": "PETG", "brand": "Generic", "rgba": "00FF00FF", "label_weight": 1000, "weight_used": 0}
    values.update(kwargs)
    spool = Spool(**values)
    db_session.add(spool)
    await db_session.commit()
    await db_session.refresh(spool)
    return spool


# ── the tag linked in a slot (N24) ───────────────────────────────────────────


class TestLinkTagInSlot:
    async def _link(self, async_client: AsyncClient, spool: Spool, printer_id: int):
        return await async_client.patch(
            f"{API}/spools/{spool.id}/link-tag",
            json={"tag_uid": TAG_UID, "tray_uuid": TRAY_UUID, "printer_id": printer_id, "ams_id": 0, "tray_id": 0},
        )

    async def test_a_spool_with_a_preset_of_its_own_gets_it(self, async_client, db_session, printer_factory):
        printer = await printer_factory()
        spool = await _spool(db_session, filament_family_id="GFG99")
        with _printer(_status()) as client:
            resp = await self._link(async_client, spool, printer.id)
        assert resp.status_code == 200, resp.text
        assert _sent_presets(client) == ["GFG99"]

    async def test_a_spool_without_one_keeps_the_tags_profile(self, async_client, db_session, printer_factory):
        printer = await printer_factory()
        spool = await _spool(db_session)
        with _printer(_status()) as client:
            resp = await self._link(async_client, spool, printer.id)
        assert resp.status_code == 200, resp.text
        client.ams_set_filament_setting.assert_not_called()

    async def test_not_into_the_slot_a_running_print_feeds_from(self, async_client, db_session, printer_factory):
        """The door admits the slot (its print is charged by the correction rule); the preset waits."""
        printer = await printer_factory()
        spool = await _spool(db_session, filament_family_id="GFG99")
        with _printer(_status("RUNNING", tray_now=0)) as client:
            resp = await self._link(async_client, spool, printer.id)
        assert resp.status_code == 200, resp.text
        rows = (await db_session.execute(select(SpoolAssignment.spool_id))).scalars().all()
        assert list(rows) == [spool.id]
        client.ams_set_filament_setting.assert_not_called()

    async def test_a_link_held_by_the_print_goes_out_after_it(self, async_client, db_session, printer_factory):
        """The AMS pass's first report after the print -- a kept slot's call -- sends it (R8-L2)."""
        printer = await printer_factory()
        spool = await _spool(db_session, filament_family_id="GFG99")
        with _printer(_status("RUNNING", tray_now=0)) as client:
            resp = await self._link(async_client, spool, printer.id)
        assert resp.status_code == 200, resp.text
        client.ams_set_filament_setting.assert_not_called()

        await db_session.refresh(spool)
        with _printer(_status("FINISH")) as client:
            sent = await tag_preset.apply_internal_spool_preset(
                db_session,
                printer_id=printer.id,
                ams_id=0,
                tray_id=0,
                spool=spool,
                current_tray=_tray(),
                new_load=False,
            )
        assert sent is True
        assert _sent_presets(client) == ["GFG99"]


# ── Re-read RFID ─────────────────────────────────────────────────────────────


@pytest.fixture
def _own_sessions(db_session):
    @asynccontextmanager
    async def _session_ctx():
        yield db_session

    with patch("backend.app.core.database.async_session", _session_ctx):
        yield


async def _reread(printer_id: int, ams_id: int = 0, slot: int = 0) -> bool:
    from backend.app.api.routes.printers import _apply_tag_preset_after_refresh

    return await _apply_tag_preset_after_refresh(printer_id, ams_id, slot)


def _h3c_mid_print(tagged_slot: int):
    """An H3C printing on the hotend of dock 6 (rack slot 6); dock 2 holds rack slot 2 at its inlet."""
    from backend.app.services.bambu_mqtt import BambuMQTTClient

    frame = copy.deepcopy(H3C_FRAME)
    frame["device"]["nozzle"]["info"][2]["snow"] = (32 << 8) | 2
    tray = frame["ams"]["ams"][0]["tray"][tagged_slot]
    tray.update(tray_type="PETG", tray_info_idx="GFG00", tag_uid=TAG_UID, tray_uuid=TRAY_UUID)
    client = BambuMQTTClient(ip_address="192.0.2.1", serial_number="H3C0001", access_code="x", model="H3C")
    client._process_message({"print": frame})
    client.state.state = "RUNNING"
    return client


@pytest.mark.usefixtures("_own_sessions")
class TestReReadBuiltIn:
    async def _assigned(self, db_session, printer_factory, **spool_fields):
        printer = await printer_factory()
        spool = await _spool(db_session, tag_uid=TAG_UID, tray_uuid=TRAY_UUID, **spool_fields)
        db_session.add(SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=0, tray_id=0))
        await db_session.commit()
        return printer

    async def test_the_spools_own_preset_goes_back(self, db_session, printer_factory):
        printer = await self._assigned(db_session, printer_factory, filament_family_id="GFG99")
        with _printer(_status()) as client:
            assert await _reread(printer.id) is True
        assert _sent_presets(client) == ["GFG99"]

    async def test_not_mid_print_into_the_fed_slot(self, db_session, printer_factory):
        printer = await self._assigned(db_session, printer_factory, filament_family_id="GFG99")
        with _printer(_status("RUNNING", tray_now=0)) as client:
            assert await _reread(printer.id) is False
        client.ams_set_filament_setting.assert_not_called()

    @pytest.mark.parametrize("slot", [6, 2], ids=["the-mounted-hotends-tray", "a-docked-hotends-tray"])
    async def test_not_mid_print_on_a_direct_rack(self, db_session, printer_factory, slot):
        """A direct rack reads a slot mid-print (R8-L1): neither the tray the toolhead prints from
        nor one loaded into a docked hotend, which a multi-tool print switches to without a reload."""
        printer = await printer_factory()
        spool = await _spool(db_session, tag_uid=TAG_UID, tray_uuid=TRAY_UUID, filament_family_id="GFG99")
        db_session.add(SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=32, tray_id=slot))
        await db_session.commit()
        rack = _h3c_mid_print(slot)
        with patch.dict(printer_manager._clients, {printer.id: rack}), _printer(rack.state) as client:
            reached = AsyncMock(wraps=tag_preset.apply_internal_spool_preset)
            with patch.object(tag_preset, "apply_internal_spool_preset", new=reached):
                assert await _reread(printer.id, 32, slot) is False
        reached.assert_awaited_once()  # the read reached the guard: the tray and its spool were found
        client.ams_set_filament_setting.assert_not_called()
        assert (printer.id, 32, slot) in tag_preset._seen  # held as a load awaited (R8-L2)

    async def test_a_slot_without_its_spool_sends_nothing(self, db_session, printer_factory):
        printer = await printer_factory()
        with _printer(_status()) as client:
            assert await _reread(printer.id) is False
        client.ams_set_filament_setting.assert_not_called()


def _spoolman_spool(**overrides) -> dict:
    spool = {
        "id": 21,
        "registered": STAMP,
        "archived": False,
        "remaining_weight": 800.0,
        "used_weight": 200.0,
        "filament": {"id": 5, "name": "PETG", "material": "PETG", "color_hex": "00FF00", "weight": 1000},
        "extra": {"tag": f'"{TRAY_UUID}"', "bambu_slicer_filament": '"GFG99"'},
    }
    spool.update(overrides)
    return spool


@pytest.mark.usefixtures("_own_sessions")
class TestReReadSpoolman:
    async def _bound(self, db_session, printer_factory, stamp: str | None = STAMP):
        printer = await printer_factory()
        db_session.add(Settings(key="spoolman_enabled", value="true"))
        db_session.add(
            SpoolmanSlotAssignment(
                printer_id=printer.id, ams_id=0, tray_id=0, spoolman_spool_id=21, spool_registered=stamp
            )
        )
        await db_session.commit()
        return printer

    @contextmanager
    def _spoolman(self, spool: dict | None, active: list[dict] | None = None):
        """``spool`` answers for the row's number; ``active`` are the spools Spoolman lists."""
        from backend.app.services.spoolman import SpoolmanClient, SpoolmanNotFoundError

        client = SpoolmanClient("http://spoolman.test")
        client.get_spool = AsyncMock(side_effect=SpoolmanNotFoundError("gone") if spool is None else None)
        client.get_spools = AsyncMock(return_value=active or [])
        if spool is not None:
            client.get_spool.return_value = spool
        apply = AsyncMock(return_value=True)
        with (
            patch("backend.app.services.spoolman.get_spoolman_client", new=AsyncMock(return_value=client)),
            patch.object(tag_preset, "apply_spoolman_spool_preset", new=apply),
        ):
            yield apply

    async def test_a_confirmed_binding_is_decided_as_a_tag_read(self, db_session, printer_factory):
        printer = await self._bound(db_session, printer_factory)
        with _printer(_status()), self._spoolman(_spoolman_spool()) as apply:
            assert await _reread(printer.id) is True
        kw = apply.await_args.kwargs
        assert (kw["spoolman_spool"]["id"], kw["tag_read"], kw["new_load"]) == (21, True, False)

    @pytest.mark.parametrize(
        "spool",
        [
            pytest.param(None, id="gone"),
            pytest.param(_spoolman_spool(registered="2026-11-01T10:00:00Z"), id="another-spool-with-the-number"),
            pytest.param(_spoolman_spool(archived=True), id="archived"),
            pytest.param(
                _spoolman_spool(extra={"tag": '"0011223344556677"', "bambu_slicer_filament": '"GFG99"'}),
                id="the-slot-reads-another-reel",
            ),
        ],
    )
    async def test_a_binding_that_does_not_hold_sends_nothing(self, db_session, printer_factory, spool):
        printer = await self._bound(db_session, printer_factory)
        with _printer(_status()), self._spoolman(spool) as apply:
            assert await _reread(printer.id) is False
        apply.assert_not_awaited()

    async def test_a_row_from_before_m266_adopts_the_stamp_first(self, db_session, printer_factory):
        printer = await self._bound(db_session, printer_factory, stamp=None)
        with _printer(_status()), self._spoolman(_spoolman_spool()) as apply:
            assert await _reread(printer.id) is True
        apply.assert_awaited_once()
        row = (
            await db_session.execute(select(SpoolmanSlotAssignment).execution_options(populate_existing=True))
        ).scalar_one()
        assert spoolman_spool_identity.instant(row.spool_registered) == spoolman_spool_identity.instant(STAMP)

    async def _unbound(self, db_session, printer_factory):
        printer = await printer_factory()
        db_session.add(Settings(key="spoolman_enabled", value="true"))
        await db_session.commit()
        return printer

    async def test_no_binding_and_an_unknown_tag_sends_nothing(self, db_session, printer_factory):
        printer = await self._unbound(db_session, printer_factory)
        others = [_spoolman_spool(extra={"tag": '"0011223344556677"'}), _spoolman_spool(id=22, extra={})]
        with _printer(_status()), self._spoolman(_spoolman_spool(), active=others) as apply:
            assert await _reread(printer.id) is False
        apply.assert_not_awaited()

    @pytest.mark.parametrize("tag", [TRAY_UUID, TAG_UID, TAG_UID[:8]], ids=["reel", "chip-as-read", "chip-alone"])
    async def test_without_a_binding_the_tag_names_the_spool(self, db_session, printer_factory, tag):
        """As the automatic AMS pass finds it, which writes no slot row."""
        printer = await self._unbound(db_session, printer_factory)
        reel = _spoolman_spool(extra={"tag": f'"{tag}"'})
        with _printer(_status()), self._spoolman(None, active=[_spoolman_spool(id=22, extra={}), reel]) as apply:
            assert await _reread(printer.id) is True
        kw = apply.await_args.kwargs
        assert (kw["spoolman_spool"]["id"], kw["tag_read"], kw["new_load"]) == (21, True, False)

    async def test_a_binding_of_the_reel_before_gives_way_to_the_tag(self, db_session, printer_factory):
        """A swap waits for its print to be charged with the old row in place; the slot reads another spool's reel."""
        printer = await self._bound(db_session, printer_factory)
        before = _spoolman_spool(extra={"tag": '"0011223344556677"'})
        with _printer(_status()), self._spoolman(before, active=[before, _spoolman_spool(id=22)]) as apply:
            assert await _reread(printer.id) is True
        assert apply.await_args.kwargs["spoolman_spool"]["id"] == 22
