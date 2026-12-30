"""What BamDude looks after when the order is closed, says of a report that does not go, and leaves alone after a
restore (spec drukarmy-shipping, §8–§9).

PrintArmy is the fake of ``test_drukarmy_calls``. The same tests run on PostgreSQL
(``test_drukarmy_afterwards_postgres.py``).
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import delete, update

from backend.app.models.drukarmy import DrukArmyReport
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.services import drukarmy_restore
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_news import headlines, inbox, template, words  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_reports import Ships, ships  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND
from backend.tests.integration.test_drukarmy_takes import API, farm, ukrainian  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

A = "20450012345678"
DAY = 24 * 60
NOT_SENT = "звіт не відправлено"


async def is_gone(ships: Ships) -> None:
    resp = await ships.farm.client.delete(f"/api/v1/projects/{ships.project}")
    assert resp.status_code == 200, resp.text


async def holds(ships: Ships) -> None:
    """The database was restored from a copy, and nobody has let it go on yet."""
    ships.db.add(Settings(key=drukarmy_restore.HELD, value="true"))
    await ships.db.commit()


async def goes_on(ships: Ships) -> None:
    await ships.db.execute(delete(Settings).where(Settings.key == drukarmy_restore.HELD))
    await ships.db.commit()


# --- the parcel of a closed order --------------------------------------------------------------------


@pytest.mark.parametrize("how", ["completed", "cancelled", "deleted"])
async def test_a_parcel_is_looked_after_once_a_day(ships, how):
    """Where it is and how it was rated, whatever became of its order. Nothing is written there."""
    await ships.goes(20, waybill=A, complete=how != "cancelled")
    if how == "cancelled":
        await ships.becomes(how)
        await ships.passes(2)
    if how == "deleted":
        await is_gone(ships)
    await ships.passes(ROUND + 6)
    puts = len(ships.there.puts)
    ships.reads()
    await ships.passes(DAY - ROUND - 20)
    assert ships.reads() == []
    (report,) = ships.there.reports()
    report["ttn_status"] = "received"
    await ships.passes(40)
    assert ((await ships.report_row()).parcel, len(ships.reads())) == ("received", 1)
    ships.there.rate(report["id"], "good")
    await ships.passes(DAY + 10)
    assert (await ships.report_row()).quality == "good"
    ships.reads()
    await ships.lives(3)
    assert (ships.reads(), len(ships.there.puts)) == ([], puts)


async def test_nobody_rates_it(ships):
    await ships.goes(20, complete=True)
    await ships.lives(59)
    ships.reads()
    await ships.lives(5)
    assert len(ships.reads()) in (1, 2)
    await ships.lives(5)
    assert ships.reads() == []


async def test_a_report_of_a_completed_order_waits(ships):
    """As often as for an active order; the take is neither changed nor kept in work by it."""
    ships.there.ship(ships.number, 20)
    await ships.goes(20, complete=True)
    assert await ships.states() == ["asking", "there"]
    await ships.passes(10)
    ships.reads()
    await ships.lives(2)
    assert 90 <= ships.reads().count("") <= 100
    assert (ships.there.puts, len(ships.sent())) == ([], 0)


# --- told once ------------------------------------------------------------------------------------------


async def test_a_refused_report_is_told_once(ships):
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(4, waybill=A)
    assert await headlines(ships) == []
    await ships.passes(1)
    assert await headlines(ships) == [NOT_SENT]
    assert await words(ships) == [
        "Накладна DN-0001 на 4 шт. не дійшла до ДрукАрмії. "
        "ДрукАрмія вже має цю ТТН в іншому звіті того самого запиту на друк."
    ]
    await ships.done("retry")
    await ships.passes(ROUND + 70)
    await ships.restarts()
    await ships.passes(70)
    assert (await ships.states())[0] == "refused"
    assert await headlines(ships) == [NOT_SENT]


async def test_an_hour_without_going(ships):
    with ships.offline():
        await ships.goes(4)
        await ships.passes(55)
        assert await headlines(ships) == []
        await ships.passes(10)
        assert await headlines(ships) == [NOT_SENT]
        await ships.passes(120)
    await ships.passes(6)
    assert (await ships.states(), await headlines(ships)) == (["there"], [NOT_SENT])
    (what,) = await words(ships)
    assert what.startswith("Накладна DN-0001 на 4 шт. не дійшла до ДрукАрмії. ДрукАрмія")


async def test_an_hour_with_nobody_running(ships):
    """It goes at the first pass after a long night, and that is no news."""
    with ships.offline():
        await ships.goes(4)
    await ships.runtime.stop()
    ships.there.clock.forward(12 * 3600)
    await ships.restarts()
    await ships.passes(3)
    assert (await ships.states(), await headlines(ships)) == (["there"], [])


async def test_a_question_nobody_answers(ships):
    ships.there.ship(ships.number, 4)
    await ships.goes(4)
    await ships.passes(70)
    assert await headlines(ships) == [NOT_SENT]
    assert (await words(ships))[0].endswith("На сайті є схожий звіт: скажіть, чи це він.")


async def test_nobody_to_ask_drukarmy_for(ships):
    """Who took it is not connected any more: the connection's end is told by itself, and so is the parcel."""
    await ships.issues(4)
    await ships.db.execute(update(User).where(User.id == ships.user.id).values(drukarmy_refresh_token=None))
    await ships.db.commit()
    await ships.runs()
    await ships.passes(70)
    # The hurried pass may have read the connection before it was gone: then its end has a notice of its own.
    assert await ships.states() == ["waiting"]
    assert [said for said in await headlines(ships) if said != "підключення скінчилося"] == [NOT_SENT]
    assert "підключити" in (await words(ships))[-1]


async def test_told_of_a_deleted_order_too(ships):
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(4, waybill=A)
    await is_gone(ships)
    await ships.passes(1)
    assert await headlines(ships) == [NOT_SENT]
    (row,) = await inbox(ships)
    assert row.extra_data == {"url": "/projects"}
    assert row.message.split("\n", 1)[0] == f"Запит {(await ships.row()).request_id} · замовлення видалено"


async def test_reported_anew_after_it_was_given_up(ships):
    """That is another report, with an hour of its own."""
    with ships.offline():
        await ships.goes(4)
        await ships.passes(70)
        await ships.done("drop")
        (photo,) = ships.farm.said(await ships.farm.client.get(f"{API}/orders/{ships.project}/photos"))
        body = {"issue_id": ships.issue, "method": "np", "photos": [photo["id"]]}
        ships.farm.said(await ships.pressed("POST", f"{API}/orders/{ships.project}/reports", body))
        await ships.runs()
        await ships.passes(50)
        assert len(await headlines(ships)) == 1
        await ships.passes(20)
        assert len(await headlines(ships)) == 2


# --- after a restore ----------------------------------------------------------------------------------------


async def test_held_nothing_goes_by_itself(ships):
    with ships.offline():
        await ships.goes(8, waybill=A)
        await ships.goes(12)
    await ships.becomes("completed")
    await holds(ships)
    ships.reads()
    await ships.lives(1)
    assert (ships.reads(), ships.there.puts, ships.sent(), await headlines(ships)) == ([], [], [], [])
    await ships.done("retry", report=(await ships.rows())[0].id)
    assert (ships.quantities_there(), ships.there.puts) == ([8], [])
    await goes_on(ships)
    await ships.passes(6)
    assert (ships.quantities_there(), ships.there.one(ships.number)["archived"]) == ([8, 12], True)


@pytest.mark.parametrize("waybill", [A, None])
async def test_a_copy_older_than_its_report(ships, waybill):
    """The living farm has sent it already."""
    await ships.goes(8, waybill=waybill)
    nothing = dict.fromkeys(("da_id", "da_code", "da_quantity", "sent_at", "sent_waybill", "agreed_waybill"))
    await ships.db.execute(update(DrukArmyReport).values(state="waiting", known=[], **nothing))
    await ships.db.commit()
    await holds(ships)
    await ships.restarts()
    await ships.passes(ROUND)
    assert await ships.states() == ["waiting"]
    await goes_on(ships)
    await ships.passes(3)
    assert await ships.states() == (["there"] if waybill else ["asking", "there"])
    if not waybill:
        await ships.done("answer", site_report=ships.there.reports()[0]["id"], same=True)
    await ships.passes(ROUND)
    assert (await ships.states(), ships.quantities_there(), len(ships.sent())) == (["there"], [8], 1)


async def test_a_farm_without_a_connection(ships, monkeypatch):
    """Nothing is asked for a farm that has never heard of PrintArmy – or has left it."""
    await ships.db.execute(update(User).values(drukarmy_refresh_token=None, drukarmy_code=None))
    await ships.db.commit()
    calls: list[httpx.Request] = []
    asked = type(ships.there).__call__

    async def counted(self, request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return await asked(self, request)

    monkeypatch.setattr(type(ships.there), "__call__", counted)
    await ships.issues(4, report=False)
    await ships.becomes("completed")
    await ships.lives(2)
    assert calls == []
