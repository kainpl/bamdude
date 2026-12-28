"""An operator and the insertion/resume callback compete for one replacement."""

import pytest
from sqlalchemy import select

from backend.app.models.print_usage_event import EVENT_SPOOL_LOADED
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.services.auto_stock_spool import available_filters, claim_on_external_resume, claim_on_insertion
from backend.app.services.print_usage_journal import load_events
from backend.app.services.printer_manager import printer_manager
from backend.tests.integration.test_auto_stock_external_resume import setup
from backend.tests.unit.services.test_auto_stock_spool import event, manager, printer, spool

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]
URL = "/api/v1/inventory/assignments/next-full/"


def body(option):
    return {k: option[k] for k in ("spool_id", "ams_id", "tray_id", "preview_token")}


@pytest.mark.parametrize("automatic_first", [True, False])
async def test_one_insertion(async_client, db_session, printer_factory, monkeypatch, automatic_first):
    p = await printer(printer_factory)
    url = URL + str(p.id)
    pm, state, tray = manager()
    state.state = "IDLE"
    monkeypatch.setattr(printer_manager, "get_status", pm.get_status)
    (empty,) = (await async_client.get(url)).json()
    assert empty["spool_id"] is None and empty["preview_token"] is None
    await spool(db_session, weight_used=200)
    first = await spool(db_session)
    await spool(db_session)
    (option,) = (await async_client.get(url)).json()
    assert option["spool_id"] == first.id
    edge = event()
    if automatic_first:
        result = await claim_on_insertion(db_session, printer_id=p.id, event=edge, manager=pm)
        assert result["reason"] == "assigned"
    response = await async_client.post(url, json=body(option))
    assert response.status_code == (409 if automatic_first else 200), response.text
    if not automatic_first:
        result = await claim_on_insertion(db_session, printer_id=p.id, event=edge, manager=pm)
        assert result["reason"] == "assignment_priority"
    assert (await async_client.post(url, json=body(option))).status_code == 409
    assert (await async_client.get(url)).json() == []
    assert (await db_session.scalars(select(SpoolAssignment.spool_id))).all() == [first.id]


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("automatic_first", [True, False])
async def test_one_external_replacement(
    async_client, db_session, printer_factory, tmp_path, monkeypatch, slot, automatic_first
):
    p, old, new, archive, pm, state, resume = await setup(db_session, printer_factory, tmp_path, slot)
    old.weight_used = 0
    old.last_used = None
    await db_session.commit()
    monkeypatch.setattr(printer_manager, "get_status", pm.get_status)
    await spool(db_session)
    url = URL + str(p.id)
    state.raw_data["vt_tray"].append({"id": 255 - slot})
    state.state = "RUNNING" if automatic_first else "PAUSE"
    (option,) = (await async_client.get(url)).json()
    assert (option["ams_id"], option["tray_id"], option["previous_spool_id"]) == (255, slot, old.id)
    if automatic_first:
        assert (await claim_on_external_resume(db_session, printer_id=p.id, event=resume, manager=pm))[
            "reason"
        ] == "assigned"
    response = await async_client.post(url, json=body(option))
    assert response.status_code == (409 if automatic_first else 200), response.text
    state.state = "RUNNING"
    assert (await claim_on_external_resume(db_session, printer_id=p.id, event=resume, manager=pm))[
        "reason"
    ] == "no_unambiguous_external_runout"
    assert (await async_client.post(url, json=body(option))).status_code == 409
    assert (await db_session.scalars(select(SpoolAssignment.spool_id))).all() == [new.id]
    assert not await db_session.scalar(select(Spool.id).where(Spool.id == old.id, *available_filters()))
    rows = await load_events(db_session, p.id, archive.id)
    assert [(e.spool_id, e.layer_num) for e in rows if e.event == EVENT_SPOOL_LOADED] == [(new.id, 140)]


async def test_stale_or_misdirected_preview(async_client, db_session, printer_factory, monkeypatch):
    p = await printer(printer_factory)
    url = URL + str(p.id)
    pm, state, tray = manager()
    state.state = "FINISH"
    monkeypatch.setattr(printer_manager, "get_status", pm.get_status)
    await spool(db_session)
    other = await spool(db_session)
    (option,) = (await async_client.get(url)).json()
    for change in [{"preview_token": "bad"}, {"spool_id": other.id}, {"tray_id": 1}]:
        assert (await async_client.post(url, json=body(option) | change)).status_code == 409
    tray["tag_uid"] = "1234567890ABCDEF"
    assert (await async_client.post(url, json=body(option))).status_code == 409
    tray["tag_uid"] = ""
    state.connection_generation += 1
    assert (await async_client.post(url, json=body(option))).status_code == 409
    state.connected = False
    assert (await async_client.get(url)).json() == []
    assert await db_session.scalar(select(SpoolAssignment.id)) is None


async def test_reader_cannot_preview_or_claim(async_client, db_session, printer_factory):
    from backend.app.core.permissions import Permission
    from backend.tests.auth_helpers import mint_test_access
    from backend.tests.integration.test_api_key_owner_authority import _user

    p = await printer(printer_factory)
    url = URL + str(p.id)
    await _user(
        db_session, "stock_reader", [Permission.INVENTORY_READ.value, Permission.INVENTORY_VIEW_ASSIGNMENTS.value]
    )
    headers = {"Authorization": "Bearer " + await mint_test_access(db_session, username="stock_reader")}
    assert (await async_client.get(url, headers=headers)).status_code == 403
    payload = {"spool_id": 1, "preview_token": "bad", "ams_id": 0, "tray_id": 0}
    assert (await async_client.post(url, json=payload, headers=headers)).status_code == 403


async def test_two_phones_idle_replacement(async_client, db_session, printer_factory, monkeypatch):
    p = await printer(printer_factory)
    pm, state, _ = manager()
    state.state = "IDLE"
    monkeypatch.setattr(printer_manager, "get_status", pm.get_status)
    old = await spool(db_session, weight_used=700)
    db_session.add(SpoolAssignment(printer_id=p.id, ams_id=0, tray_id=0, spool_id=old.id))
    await db_session.commit()
    first = await spool(db_session)
    await spool(db_session)
    url = URL + str(p.id)
    (left,) = (await async_client.get(url)).json()
    (right,) = (await async_client.get(url)).json()
    assert left["previous_spool_id"] == old.id
    assert (await async_client.post(url, json=body(left))).json() == {"spool_id": first.id}
    assert (await async_client.post(url, json=body(right))).status_code == 409
    assert (await db_session.scalars(select(SpoolAssignment.spool_id))).all() == [first.id]
    await db_session.refresh(old)
    assert old.weight_used == 700
