"""A spool's own preset the printer refused after a load is sent once more (upstream #4037).

A printer can refuse the send right after it read the tag; the slot then goes on reporting the tag's id, which the
wait for the printer's answer takes for a report from before the send. The read-back that times out sends it again,
once per load -- never over a filament picked meanwhile, never on a slot a running print feeds from. An external
input that reads tags (an H3C's, upstream #3992) and a Spoolman spool the AMS pass found by its tag, which leaves no
slot row behind, get it as well.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from backend.app import main as main_module
from backend.app.models.settings import Settings
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.services import tag_preset
from backend.tests.integration.test_tag_preset_doors import (  # noqa: F401 -- fixtures
    TAG_UID,
    TRAY_UUID,
    TestReReadSpoolman as _Doors,
    _fresh_process,
    _own_sessions,
    _printer,
    _sent_presets,
    _spool,
    _spoolman_spool,
    _status,
    _tray,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration, pytest.mark.usefixtures("_own_sessions")]

OWN, TAGS = "GFG99", "GFG00"


def _refused(expected: str = OWN, actual: str | None = TAGS) -> dict:
    return {"expected_tray_info_idx": expected, "actual_tray_info_idx": actual, "saw_tray": actual is not None}


def _showing(idx: str, state: str = "IDLE", tray_now: int = 255):
    status = _status(state, tray_now)
    status.raw_data["ams"]["ams"][0]["tray"][0]["tray_info_idx"] = idx
    return status


def _on_input_248():
    status = _status()
    status.raw_data = {"ams": [{"id": 32, "tray": [{"id": 7, "tray_type": ""}]}], "vt_tray": [_tray() | {"id": "248"}]}
    return status


async def _report(db, printer, spool, idx: str = TAGS, *, new_load: bool = False) -> list[str]:
    """One AMS report of the slot, as the AMS pass decides it."""
    with _printer(_showing(idx)) as client:
        await tag_preset.apply_internal_spool_preset(
            db,
            printer_id=printer.id,
            ams_id=0,
            tray_id=0,
            spool=spool,
            current_tray=_tray() | {"tray_info_idx": idx},
            new_load=new_load,
        )
    return _sent_presets(client)


async def _read_back(printer, detail: dict, *, showing: str = TAGS, state: str = "IDLE", tray_now: int = 255):
    with _printer(_showing(showing, state, tray_now)) as client:
        await main_module.on_assignment_verified(printer.id, 0, 0, False, detail)
    return _sent_presets(client)


@pytest.fixture
async def refused(db_session, printer_factory):
    """The spool was loaded, its preset sent, and the slot still reports the tag's profile."""
    printer = await printer_factory()
    spool = await _spool(db_session, tag_uid=TAG_UID, tray_uuid=TRAY_UUID, filament_family_id=OWN)
    db_session.add(SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=0, tray_id=0))
    await db_session.commit()
    assert await _report(db_session, printer, spool, new_load=True) == [OWN]
    assert await _report(db_session, printer, spool) == []
    return printer, spool


async def test_it_is_sent_once_more_and_only_once(refused):
    printer, _spool_row = refused

    assert await _read_back(printer, _refused()) == [OWN]
    assert await _read_back(printer, _refused()) == []


async def test_the_next_load_has_its_own_second_try(db_session, refused):
    printer, spool = refused
    await _read_back(printer, _refused())
    tag_preset.forget_empty_slots(printer.id, [{"id": 0, "tray": [{"id": 0, "tray_type": ""}]}])
    assert await _report(db_session, printer, spool) == [OWN]
    assert await _report(db_session, printer, spool) == []

    assert await _read_back(printer, _refused()) == [OWN]


async def test_a_filament_picked_for_the_slot_since_stays(db_session, refused):
    printer, spool = refused
    await _report(db_session, printer, spool, "P4d6a1c2")

    assert await _read_back(printer, _refused(actual="P4D6A1C2"), showing="P4d6a1c2") == []


async def test_a_pick_the_ams_pass_has_not_seen_yet_stays_too(refused):
    printer, _spool_row = refused

    assert await _read_back(printer, _refused(actual="P4D6A1C2"), showing="P4d6a1c2") == []


async def test_another_doors_send_is_not_ours(refused):
    printer, _spool_row = refused

    assert await _read_back(printer, _refused(expected="GFL99")) == []


async def test_a_confirmed_send_is_left_alone(refused):
    printer, _spool_row = refused

    with _printer(_showing(OWN)) as client:
        await main_module.on_assignment_verified(printer.id, 0, 0, True, {"tray_info_idx": OWN})
    assert _sent_presets(client) == []


async def test_a_slot_a_running_print_feeds_from_waits_for_the_print(db_session, refused):
    printer, spool = refused

    assert await _read_back(printer, _refused(), state="RUNNING", tray_now=0) == []
    # The first report after the print decides it, as for a load the print held.
    assert await _report(db_session, printer, spool) == [OWN]


async def test_a_spoolman_spool_is_sent_once_more_too(db_session, printer_factory):
    doors = _Doors()
    printer = await doors._bound(db_session, printer_factory)
    key = (printer.id, 0, 0)
    tag_preset._seen[key] = tag_preset._Seen("spoolman:21", TAGS, awaiting_answer=True, tag_idx=TAGS, sent_idx=OWN)

    with _printer(_showing(TAGS)), doors._spoolman(_spoolman_spool()) as apply:
        await main_module.on_assignment_verified(printer.id, 0, 0, False, _refused())
        await main_module.on_assignment_verified(printer.id, 0, 0, False, _refused())

    apply.assert_awaited_once()
    assert apply.await_args.kwargs["tag_read"] is True


async def test_a_spool_on_an_external_input_too(db_session, printer_factory):
    """An H3C reads the tag of a spool at a hotend's bypass inlet: input 248 is stored as (255, 3)."""
    printer = await printer_factory()
    spool = await _spool(db_session, tag_uid=TAG_UID, tray_uuid=TRAY_UUID, filament_family_id=OWN)
    db_session.add(SpoolAssignment(spool_id=spool.id, printer_id=printer.id, ams_id=255, tray_id=3))
    await db_session.commit()
    key = (printer.id, 255, 3)
    tag_preset._seen[key] = tag_preset._Seen(
        f"inventory:{spool.id}", TAGS, awaiting_answer=True, tag_idx=TAGS, sent_idx=OWN
    )

    with _printer(_on_input_248()) as client:
        await main_module.on_assignment_verified(printer.id, 255, 3, False, _refused())
    (sent,) = client.ams_set_filament_setting.call_args_list
    assert (sent.kwargs["ams_id"], sent.kwargs["tray_id"], sent.kwargs["tray_info_idx"]) == (255, 3, OWN)


@pytest.mark.parametrize("slot", [(0, 0), (255, 3)], ids=["ams", "external-input"])
async def test_a_spoolman_spool_the_ams_pass_found_by_its_tag(db_session, printer_factory, slot):
    """The automatic pass sends the preset and writes no slot row, so the tag alone names the spool."""
    printer = await printer_factory()
    db_session.add(Settings(key="spoolman_enabled", value="true"))
    await db_session.commit()
    tag_preset._seen[(printer.id, *slot)] = tag_preset._Seen(
        "spoolman:21", TAGS, awaiting_answer=True, tag_idx=TAGS, sent_idx=OWN
    )

    status = _on_input_248() if slot[0] == 255 else _showing(TAGS)
    with _printer(status), _Doors()._spoolman(None, active=[_spoolman_spool()]) as apply:
        await main_module.on_assignment_verified(printer.id, *slot, False, _refused())
        await main_module.on_assignment_verified(printer.id, *slot, False, _refused())

    apply.assert_awaited_once()
    asked = apply.await_args.kwargs
    assert (asked["ams_id"], asked["tray_id"], asked["spoolman_spool"]["id"]) == (*slot, 21)


async def test_the_result_still_reaches_the_pages(refused):
    printer, _spool_row = refused
    said = AsyncMock()
    with _printer(_showing(TAGS)), patch.object(main_module.ws_manager, "broadcast", new=said):
        await main_module.on_assignment_verified(printer.id, 0, 0, False, _refused())

    (message,) = [c.args[0] for c in said.await_args_list if c.args[0]["type"] == "spool_assignment_verified"]
    assert (message["verified"], message["printer_id"], message["slot"]) == (False, printer.id, "A1")
