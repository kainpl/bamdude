"""A person configuring an assigned slot through BamDude keeps the slot's spool.

Reported 2026-12-09: on a printer with AMS backup compatibility on, a blue
spool (#0066FF) was assigned and the printer was told "Generic PETG, black".
The operator then configured the slot by hand with their own preset and Blue
#0000FF. The live tray matched neither the fingerprint (black), nor what we
advertised (GFG99, black), nor the spool (#0066FF is 102 away from #0000FF),
and the assignment was deleted as a swap. A slot door is a person describing
the same reel: once the printer shows their write, the assignment stays.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from backend.app import main as main_module
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.services import slot_person_write

_NOT_BAMBU = "00000000000000000000000000000000"


@pytest.fixture
def main_db(monkeypatch, db_session):
    @asynccontextmanager
    async def _session_ctx():
        yield db_session

    monkeypatch.setattr("backend.app.main.async_session", _session_ctx)


@pytest.fixture(autouse=True)
def _clean_person_writes():
    slot_person_write._store.clear()
    yield
    slot_person_write._store.clear()


async def _assigned_blue_spool(db_session, printer_factory):
    """The slot as backup compatibility left it: advertised black, spool blue."""
    printer = await printer_factory()
    spool = Spool(label_weight=1000, weight_used=0, rgba="0066FFFF", color_name="Blue", material="PETG")
    db_session.add(spool)
    await db_session.commit()
    await db_session.refresh(spool)
    db_session.add(
        SpoolAssignment(
            spool_id=spool.id,
            printer_id=printer.id,
            ams_id=0,
            tray_id=3,
            fingerprint_color="000000FF",
            fingerprint_type="PETG",
        )
    )
    await db_session.commit()
    return printer, spool


def _person_configured_slot():
    return [
        {
            "id": 0,
            "tray": [
                {
                    "id": 3,
                    "state": 11,
                    "tray_type": "PETG",
                    "tray_info_idx": "P11059E1",
                    "tray_color": "0000FFFF",
                    "tray_uuid": _NOT_BAMBU,
                }
            ],
        }
    ]


async def _push(printer_id, ams_data):
    status = SimpleNamespace(state="IDLE", raw_data={})
    with (
        patch("backend.app.services.ams_backup_compatibility_apply.rebuild_once", new=AsyncMock()),
        patch.object(main_module.printer_manager, "get_status", return_value=status),
        patch.object(main_module.ws_manager, "send_printer_status", new=AsyncMock()),
        patch.object(main_module.ws_manager, "broadcast", new=AsyncMock()),
        patch.object(main_module.mqtt_relay, "on_ams_change", new=AsyncMock()),
    ):
        await main_module.on_ams_change(printer_id, ams_data)


async def _binding(db_session, printer_id):
    row = await db_session.scalar(select(SpoolAssignment).where(SpoolAssignment.printer_id == printer_id))
    if row is None:
        return None
    await db_session.refresh(row)
    return (row.spool_id, row.fingerprint_type, row.fingerprint_color)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_person_configured_colour_keeps_the_spool_and_becomes_the_fingerprint(
    db_session, printer_factory, main_db
):
    printer, spool = await _assigned_blue_spool(db_session, printer_factory)
    slot_person_write.remember(printer.id, 0, 3, tray_info_idx="P11059e1", tray_type="PETG", tray_color="0000FFFF")

    await _push(printer.id, _person_configured_slot())

    assert await _binding(db_session, printer.id) == (spool.id, "PETG", "0000FFFF")
    assert slot_person_write._store == {}, "the record is spent once the printer showed it"

    # The next push compares against the new fingerprint: nothing to decide.
    await _push(printer.id, _person_configured_slot())
    assert await _binding(db_session, printer.id) == (spool.id, "PETG", "0000FFFF")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_the_same_tray_without_a_person_write_is_still_a_swap(db_session, printer_factory, main_db):
    printer, _spool = await _assigned_blue_spool(db_session, printer_factory)

    await _push(printer.id, _person_configured_slot())

    assert await _binding(db_session, printer.id) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_write_the_printer_does_not_show_keeps_nothing(db_session, printer_factory, main_db):
    """The record speaks for what was written, not for whatever the tray shows next."""
    printer, _spool = await _assigned_blue_spool(db_session, printer_factory)
    slot_person_write.remember(printer.id, 0, 3, tray_info_idx="P11059e1", tray_type="PETG", tray_color="FF0000FF")

    await _push(printer.id, _person_configured_slot())

    assert await _binding(db_session, printer.id) is None


def test_a_record_lapses():
    slot_person_write.remember(1, 0, 3, tray_info_idx="GFG99", tray_type="PETG", tray_color="0000FFFF", now=0.0)
    tray = {"tray_info_idx": "GFG99", "tray_type": "PETG", "tray_color": "0000FFFF"}
    assert slot_person_write.matches_live(1, 0, 3, tray, now=10.0)
    assert not slot_person_write.matches_live(1, 0, 3, tray, now=slot_person_write.TTL_SECONDS + 1.0)
    assert slot_person_write._store == {}
