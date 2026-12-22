"""The webhook start asks for a staggered start's room; the state names only the printers the caller reaches."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.models.settings import Settings
from backend.app.services import print_scheduler as ps
from backend.app.services.stagger_gate import StaggerGate
from backend.tests.integration.test_webhook_start_and_stop import _call, _key, _pending, _printer_reports, _queue

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture
def gate(monkeypatch):
    gate = StaggerGate()
    monkeypatch.setattr(ps.scheduler, "stagger", gate)
    return gate


@pytest.fixture
def start(monkeypatch):
    start = AsyncMock(return_value=True)
    monkeypatch.setattr(ps.scheduler, "_start_print", start)
    return start


async def _limit_of_one(db_session):
    db_session.add_all([Settings(key="stagger_enabled", value="true"), Settings(key="stagger_concurrent", value="1")])
    await db_session.commit()


async def test_the_webhook_asks_for_room(async_client, db_session, printer_factory, monkeypatch, gate, start):
    printer, other = await printer_factory(), await printer_factory()
    await _queue(db_session, printer.id)
    await _pending(db_session, printer.id)
    await _limit_of_one(db_session)
    _printer_reports(monkeypatch, "IDLE")
    key = await _key(async_client, can_control_printer=True)
    gate.prepare(other.id, "other", 300)

    refused = await _call(async_client, "POST", f"/printer/{printer.id}/start", key)
    assert refused.status_code == 409
    assert refused.json()["detail"] == "The print was not started: Staggered start: waiting for room"
    assert start.await_count == 0
    assert gate.numbers == {}  # it does not wait, so it holds nothing back

    gate.numbers[("queue", printer.id)] = 7
    await _call(async_client, "POST", f"/printer/{printer.id}/start", key)
    assert gate.numbers == {("queue", printer.id): 7}  # the queue's own turn stays

    gate.end("other")
    gate.numbers[("queue", other.id)] = 3
    held = await _call(async_client, "POST", f"/printer/{printer.id}/start", key)
    assert held.json()["detail"] == "The print was not started: Staggered start: an earlier start goes first"

    gate.numbers.clear()
    started = await _call(async_client, "POST", f"/printer/{printer.id}/start", key)
    assert started.status_code == 200, started.text
    assert gate.numbers == {}


async def test_the_webhook_is_not_refused_by_a_place_that_is_over(
    async_client, db_session, printer_factory, monkeypatch, gate, start
):
    printer, other = await printer_factory(), await printer_factory()
    await _queue(db_session, printer.id)
    await _pending(db_session, printer.id)
    await _limit_of_one(db_session)
    _printer_reports(monkeypatch, "IDLE")
    monkeypatch.setattr(
        "backend.app.services.stagger_gate.printer_manager",
        SimpleNamespace(get_status=lambda _p: SimpleNamespace(state="IDLE", temperatures={})),
    )
    gate.commanded(other.id, "other", 300)
    gate.slots[0].saw_active = True  # it printed, and stands idle again
    gate.end("other")

    started = await _call(
        async_client, "POST", f"/printer/{printer.id}/start", await _key(async_client, can_control_printer=True)
    )
    assert started.status_code == 200, started.text


async def test_the_state_hides_waiting_printers_out_of_scope(async_client, db_session, printer_factory, gate):
    mine, foreign = await printer_factory(), await printer_factory()
    await _limit_of_one(db_session)
    gate.prepare(foreign.id, "other", 300)
    resolver = await ps.scheduler._load_stagger_resolver(db_session)
    for printer_id in (foreign.id, mine.id):
        gate.ask(("queue", printer_id), resolver, 1)

    everything = (await async_client.get("/api/v1/queue/stagger-state")).json()["groups"][0]
    assert [w["printer_id"] for w in everything["waiting"]] == [foreign.id, mine.id]

    key = await _key(async_client, can_read_status=True, printer_ids=[mine.id])
    narrow = (await async_client.get("/api/v1/queue/stagger-state", headers=key)).json()["groups"][0]
    assert [w["printer_id"] for w in narrow["waiting"]] == [mine.id]
    assert narrow["slots"] == []
    assert narrow["occupied"] == everything["occupied"]
