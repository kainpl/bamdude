"""The spool's own preset over a tag's profile, as ``on_ams_change`` decides it (C33, upstream #3514).

A reload or a re-read puts the tag's profile back on a slot that kept its assignment; a
tag read in an unassigned slot assigns the spool and is a load. Either way a spool with a
preset of its own gets it, the K-profile going with it -- so the K re-bind of the same
pass does not fire as well. Never into the slot a running print feeds from, and never on
the first report after a restart.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.app import main as main_module
from backend.app.models.filament_calibration import FilamentCalibration
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spool_k_profile import SpoolKProfile
from backend.app.services import tag_preset
from backend.tests.integration.test_slot_unlink_hold import clock, main_db  # noqa: F401 — fixtures

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

TAG_UID = "A1B2C3D4E5F60718"
TRAY_UUID = "0123456789ABCDEF0123456789ABCDEF"


@pytest.fixture(autouse=True)
def _fresh_process():
    tag_preset._seen.clear()
    yield
    tag_preset._seen.clear()


def _tagged(idx: str, tray_id: int = 0) -> dict:
    return {
        "id": tray_id,
        "exists": True,
        "state": 11,
        "tray_type": "PETG",
        "tray_color": "858585FF",
        "tray_info_idx": idx,
        "tag_uid": TAG_UID,
        "tray_uuid": TRAY_UUID,
        "remain": -1,
    }


def _empty(tray_id: int = 0) -> dict:
    return {"id": tray_id, "exists": False, "state": 9, "tray_type": ""}


async def _spool(db, *, family: str | None = "GFG99") -> Spool:
    spool = Spool(
        material="PETG",
        rgba="858585FF",
        label_weight=1000,
        weight_used=0,
        filament_family_id=family,
        tag_uid=TAG_UID,
        tray_uuid=TRAY_UUID,
        tag_type="bambulab",
    )
    db.add(spool)
    await db.commit()
    await db.refresh(spool)
    return spool


async def _assigned(db, printer_id: int, spool: Spool) -> None:
    db.add(
        SpoolAssignment(
            spool_id=spool.id,
            printer_id=printer_id,
            ams_id=0,
            tray_id=0,
            fingerprint_color="858585FF",
            fingerprint_type="PETG",
        )
    )
    await db.commit()


class Card:
    def __init__(self, printer_id: int):
        self.printer_id = printer_id
        self.configure = AsyncMock(return_value=True)
        self.k_rebind = AsyncMock(return_value=(False, None))

    async def push(self, trays: list[dict], *, state: str = "IDLE", tray_now: int = 255) -> None:
        ams = [{"id": 0, "tray": trays}]
        status = SimpleNamespace(
            state=state,
            raw_data={"ams": ams},
            connected=True,
            connection_generation=1,
            last_ams_update=1.0,
            tray_now=tray_now,
            last_loaded_tray=-1,
            tray_change_log=[],
            extruder_slots={},
            nozzles=[],
            ams_extruder_map={},
            nozzle_volume_type="standard",
            support_user_preset=True,
        )
        with (
            patch("backend.app.services.ams_backup_compatibility_apply.rebuild_once", new=AsyncMock()),
            patch("backend.app.api.routes.inventory.apply_spool_to_slot_via_mqtt", new=self.configure),
            patch("backend.app.services.calibration_service.apply_active_calibration_to_slot", new=self.k_rebind),
            patch.object(main_module.printer_manager, "get_status", return_value=status),
            patch.object(main_module.printer_manager, "get_client", return_value=None),
            patch.object(main_module.printer_manager, "get_model", return_value="P1S"),
            patch.object(main_module.printer_manager, "ensure_fresh_connection", new=AsyncMock()),
            patch.object(main_module.ws_manager, "send_printer_status", new=AsyncMock()),
            patch.object(main_module.ws_manager, "broadcast", new=AsyncMock()),
            patch.object(main_module.mqtt_relay, "on_ams_change", new=AsyncMock()),
        ):
            await main_module.on_ams_change(self.printer_id, ams)

    def sent(self) -> list[tuple[int, int]]:
        return [(call.kwargs["ams_id"], call.kwargs["tray_id"]) for call in self.configure.await_args_list]


async def test_the_tags_profile_back_on_a_kept_slot_gets_the_spools_own_preset(db_session, main_db, printer_factory):  # noqa: F811
    printer = await printer_factory()
    await _assigned(db_session, printer.id, await _spool(db_session))
    card = Card(printer.id)

    await card.push([_tagged("GFG99")])  # the first report after a restart: the slot was set before
    assert card.sent() == []
    await card.push([_tagged("GFG00")])  # a reload / re-read put the tag's profile back
    assert card.sent() == [(0, 0)]
    await card.push([_tagged("GFG99")])  # the printer's answer
    await card.push([_tagged("GFG99")])
    assert card.sent() == [(0, 0)]


async def test_a_filament_picked_for_the_slot_in_the_slicer_stays(db_session, main_db, printer_factory):  # noqa: F811
    printer = await printer_factory()
    await _assigned(db_session, printer.id, await _spool(db_session))
    card = Card(printer.id)

    await card.push([_tagged("GFG99")])
    await card.push([_tagged("P4d6a1c2")])
    assert card.sent() == []


async def test_a_tag_load_assigns_the_spool_and_sends_its_own_preset(db_session, main_db, printer_factory):  # noqa: F811
    printer = await printer_factory()
    spool = await _spool(db_session)
    card = Card(printer.id)

    await card.push([_tagged("GFG00")])
    assert card.sent() == [(0, 0)]
    assert card.configure.await_args.kwargs["spool"].id == spool.id


async def test_a_tag_load_of_the_tags_own_filament_sends_nothing(db_session, main_db, printer_factory):  # noqa: F811
    printer = await printer_factory()
    await _spool(db_session, family="GFG00")
    card = Card(printer.id)

    await card.push([_tagged("GFG00")])
    assert card.sent() == []


async def test_not_into_the_slot_a_running_print_feeds_from(db_session, main_db, printer_factory):  # noqa: F811
    printer = await printer_factory()
    await _spool(db_session)
    card = Card(printer.id)

    await card.push([_tagged("GFG00")], state="RUNNING", tray_now=0)
    assert card.sent() == []
    await card.push([_tagged("GFG00")], state="RUNNING", tray_now=0)
    assert card.sent() == []
    # The load waits for the print: the first report after it sends (R8-L2).
    await card.push([_tagged("GFG00")], state="FINISH")
    assert card.sent() == [(0, 0)]


async def test_a_slot_emptied_and_loaded_again_is_a_load(db_session, main_db, printer_factory):  # noqa: F811
    printer = await printer_factory()
    await _assigned(db_session, printer.id, await _spool(db_session))
    card = Card(printer.id)

    await card.push([_tagged("GFG99")])  # after a restart
    await card.push([_empty()])
    await card.push([_tagged("GFG00")])
    assert card.sent() == [(0, 0)]


async def test_the_k_rebind_does_not_fire_beside_the_preset_it_came_with(db_session, main_db, printer_factory):  # noqa: F811
    printer = await printer_factory()
    spool = await _spool(db_session)
    calibration = FilamentCalibration(
        printer_id=printer.id,
        filament_id="GFG99",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        cali_mode="pa_line",
        source="manual",
        name="PETG K",
    )
    db_session.add(calibration)
    await db_session.commit()
    db_session.add(SpoolKProfile(spool_id=spool.id, printer_id=printer.id, filament_calibration_id=calibration.id))
    await db_session.commit()
    await _assigned(db_session, printer.id, spool)
    card = Card(printer.id)

    await card.push([_tagged("GFG99")])
    rebinds = card.k_rebind.await_count
    assert rebinds == 1  # no preset sent: the K re-bind runs as before
    await card.push([_tagged("GFG00")])
    assert card.sent() == [(0, 0)]
    assert card.k_rebind.await_count == rebinds  # the preset carried its K-profile
