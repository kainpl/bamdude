"""The printer depreciation API: the standing, commissioning, revaluation, deletion of the latest."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.models.printer import Printer
from backend.app.models.printer_valuation import PrinterValuation
from backend.tests.integration.test_printer_scope_n62 import farm  # noqa: F401 -- N62's person fixture

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

HOUR = 3600
COMMISSION = {"new_price": 10000, "full_life_hours": 10000, "worked_hours": 3600}


def _url(printer_id: int, tail: str = "") -> str:
    return f"/api/v1/printers/{printer_id}/depreciation{tail}"


async def _printer(printer_factory, db_session, *, runtime_hours=2, rate=None):
    printer = await printer_factory()
    printer.runtime_seconds = int(runtime_hours * HOUR)
    printer.wear_cost_per_hour = rate
    await db_session.commit()
    return printer


async def test_a_printer_not_commissioned_has_no_standing(async_client, db_session, printer_factory):
    printer = await _printer(printer_factory, db_session, rate=1.5)

    answer = await async_client.get(_url(printer.id))

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["standing"] is None
    assert body["valuations"] == []
    assert body["flat_rate"] == 1.5
    assert body["runtime_hours"] == pytest.approx(2)
    assert body["printer_hours"] == pytest.approx(2)


async def test_commissioning_answers_the_standing(async_client, db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)

    answer = await async_client.post(_url(printer.id, "/commission"), json=COMMISSION)

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["printer_hours"] == pytest.approx(3600)
    standing = body["standing"]
    assert standing["rate"] == pytest.approx(1.0)
    assert standing["residual_now"] == pytest.approx(6400)
    assert standing["remaining_hours_now"] == pytest.approx(6400)
    assert standing["fully_depreciated"] is False
    (row,) = body["valuations"]
    assert (row["kind"], row["new_price"], row["full_life_hours"], row["deletable"]) == (
        "commission",
        10000,
        10000,
        True,
    )
    assert (row["residual_value"], row["remaining_hours"], row["hours_at"]) == (6400, 6400, 3600)
    stored = (await db_session.execute(select(PrinterValuation))).scalar_one()
    assert stored.printer_id == printer.id


async def test_a_revaluation_comes_first_and_only_it_is_deletable(async_client, db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    await async_client.post(_url(printer.id, "/commission"), json=COMMISSION)

    answer = await async_client.post(
        _url(printer.id, "/revaluations"), json={"residual_value": 3000, "remaining_hours": 1000, "note": "repair"}
    )

    assert answer.status_code == 200, answer.text
    rows = answer.json()["valuations"]
    assert [(r["kind"], r["deletable"]) for r in rows] == [("revaluation", True), ("commission", False)]
    assert rows[0]["note"] == "repair"
    assert answer.json()["standing"]["rate"] == pytest.approx(3.0)


async def test_deleting_the_latest_answers_what_is_left(async_client, db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    commissioned = (await async_client.post(_url(printer.id, "/commission"), json=COMMISSION)).json()
    row_id = commissioned["valuations"][0]["id"]

    answer = await async_client.delete(_url(printer.id, f"/valuations/{row_id}"))

    assert answer.status_code == 200, answer.text
    assert (answer.json()["standing"], answer.json()["valuations"]) == (None, [])
    # The printer's hours stay what the commissioning set (owner's option «б»).
    assert answer.json()["printer_hours"] == pytest.approx(3600)


@pytest.mark.parametrize(
    ("setup", "method", "tail", "body", "status", "code"),
    [
        (True, "post", "/commission", COMMISSION, 409, "already_commissioned"),
        (False, "post", "/revaluations", {"residual_value": 1, "remaining_hours": 1}, 409, "not_commissioned"),
        (True, "post", "/revaluations", {"residual_value": 1, "remaining_hours": 0}, 422, "residual_without_life"),
        (True, "delete", "/valuations/999999", None, 409, "not_latest_valuation"),
    ],
)
async def test_refusals_carry_their_code(
    async_client, db_session, printer_factory, setup, method, tail, body, status, code
):
    printer = await _printer(printer_factory, db_session)
    if setup:
        await async_client.post(_url(printer.id, "/commission"), json=COMMISSION)

    answer = await async_client.request(method.upper(), _url(printer.id, tail), json=body)

    assert answer.status_code == status, answer.text
    assert answer.json()["detail"]["error"] == code
    assert answer.json()["detail"]["message"]


async def test_worked_hours_below_the_counter_are_refused(async_client, db_session, printer_factory):
    printer = await _printer(printer_factory, db_session, runtime_hours=4000)

    answer = await async_client.post(_url(printer.id, "/commission"), json=COMMISSION)

    assert answer.status_code == 422, answer.text
    assert answer.json()["detail"]["error"] == "worked_below_counter"


@pytest.mark.parametrize(
    "body",
    [
        {**COMMISSION, "new_price": 0},
        {**COMMISSION, "full_life_hours": -1},
        {**COMMISSION, "worked_hours": -1},
        {**COMMISSION, "paid_price": -5},
        {**COMMISSION, "note": "x" * 501},
    ],
)
async def test_unreadable_inputs_are_refused(async_client, db_session, printer_factory, body):
    printer = await _printer(printer_factory, db_session)

    assert (await async_client.post(_url(printer.id, "/commission"), json=body)).status_code == 422


async def test_an_unknown_printer_is_404(async_client):
    assert (await async_client.get(_url(999999))).status_code == 404
    assert (await async_client.post(_url(999999, "/commission"), json=COMMISSION)).status_code == 404


async def test_a_person_outside_the_printer_scope_reads_404(async_client, farm):  # noqa: F811
    alice = farm["alice"]

    assert (await async_client.get(_url(farm["a"].id), headers=alice)).status_code == 200
    assert (await async_client.get(_url(farm["b"].id), headers=alice)).status_code == 404
    refused = await async_client.post(_url(farm["b"].id, "/commission"), json=COMMISSION, headers=alice)
    assert refused.status_code == 404


async def test_deleting_a_printer_removes_its_valuations(async_client, db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    await async_client.post(_url(printer.id, "/commission"), json=COMMISSION)

    deleted = await async_client.delete(f"/api/v1/printers/{printer.id}")

    assert deleted.status_code in (200, 204), deleted.text
    assert (await db_session.execute(select(PrinterValuation))).scalars().all() == []
    assert await db_session.scalar(select(Printer.id).where(Printer.id == printer.id)) is None


async def test_a_key_reads_only_its_printers_and_writes_nothing(async_client, farm):  # noqa: F811
    created = await async_client.post(
        "/api/v1/api-keys/", json={"name": "status", "can_read_status": True, "printer_ids": [farm["a"].id]}
    )
    assert created.status_code in (200, 201), created.text
    key = {"X-API-Key": created.json()["key"]}

    assert (await async_client.get(_url(farm["a"].id), headers=key)).status_code == 200
    assert (await async_client.get(_url(farm["b"].id), headers=key)).status_code == 403
    written = await async_client.post(_url(farm["a"].id, "/commission"), json=COMMISSION, headers=key)
    assert written.status_code == 403, written.text
