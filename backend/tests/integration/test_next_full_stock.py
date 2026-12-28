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
    assert (await async_client.post(url, json=body(left))).json()["spool_id"] == first.id
    assert (await async_client.post(url, json=body(right))).status_code == 409
    assert (await db_session.scalars(select(SpoolAssignment.spool_id))).all() == [first.id]
    await db_session.refresh(old)
    assert old.weight_used == 700


@pytest.mark.parametrize("feeding", [False, True])
async def test_the_slot_is_set_up_and_the_pages_are_told(
    async_client, db_session, printer_factory, tmp_path, monkeypatch, feeding
):
    """As at the other two doors. A slot the print feeds from is left alone, and its settings stay owed."""
    from backend.app.api.routes import inventory

    if feeding:
        p, *_, pm, state, _ = await setup(db_session, printer_factory, tmp_path, 0)
        state.state, slot = "PAUSE", (255, 0)
    else:
        p = await printer(printer_factory)
        pm, state, _ = manager()
        state.state, slot = "IDLE", (0, 0)
        await spool(db_session)
    monkeypatch.setattr(printer_manager, "get_status", pm.get_status)
    sent, told = _watch_the_slot(monkeypatch, inventory, True)
    (option,) = (await async_client.get(URL + str(p.id))).json()
    assert (option["ams_id"], option["tray_id"]) == slot
    response = await async_client.post(URL + str(p.id), json=body(option))
    assert response.status_code == 200, response.text
    assert response.json() == {"spool_id": option["spool_id"], "configured": not feeding}
    assert sent == ([] if feeding else [(p.id, *slot, option["spool_id"])])
    assert {"type": "spool_assignment_changed", "printer_id": p.id, "ams_id": slot[0], "tray_id": slot[1]} in told
    row = await db_session.scalar(select(SpoolAssignment).execution_options(populate_existing=True))
    # Without a fingerprint the settings are still owed: the AMS pass sends them once the print is over.
    assert bool(row.fingerprint_type) is not feeding


@pytest.mark.parametrize("published", [False, RuntimeError("synthetic")])
async def test_settings_that_did_not_go_out_stay_owed(
    async_client, db_session, printer_factory, monkeypatch, published
):
    from backend.app.api.routes import inventory

    p = await printer(printer_factory)
    pm, state, _ = manager()
    state.state = "IDLE"
    monkeypatch.setattr(printer_manager, "get_status", pm.get_status)
    await spool(db_session)
    _watch_the_slot(monkeypatch, inventory, published)
    (option,) = (await async_client.get(URL + str(p.id))).json()
    response = await async_client.post(URL + str(p.id), json=body(option))
    assert response.status_code == 200 and response.json()["configured"] is False
    row = await db_session.scalar(select(SpoolAssignment).execution_options(populate_existing=True))
    assert row.spool_id == option["spool_id"] and not row.fingerprint_type


def _watch_the_slot(monkeypatch, inventory, published):
    sent, told = [], []

    async def publish(**kw):
        sent.append((kw["printer_id"], kw["ams_id"], kw["tray_id"], kw["spool"].id))
        if isinstance(published, Exception):
            raise published
        return published

    async def broadcast(message):
        told.append(message)

    monkeypatch.setattr(inventory, "apply_spool_to_slot_via_mqtt", publish)
    monkeypatch.setattr(inventory.ws_manager, "broadcast", broadcast)
    return sent, told


async def test_a_changed_choice_is_refused_with_a_code_and_a_sentence(
    async_client, db_session, printer_factory, monkeypatch
):
    p = await printer(printer_factory)
    pm, state, _ = manager()
    state.state = "IDLE"
    monkeypatch.setattr(printer_manager, "get_status", pm.get_status)
    await spool(db_session)
    (option,) = (await async_client.get(URL + str(p.id))).json()
    state.connection_generation += 1
    response = await async_client.post(URL + str(p.id), json=body(option))
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["error"] == "stock_choice_changed" and " " in detail["message"]
