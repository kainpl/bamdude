"""What becomes of a PrintArmy take is told to who took it, once (spec drukarmy-progress, §5).

A notice comes of a change between two readings, whoever reads. PrintArmy is the fake of
``test_drukarmy_calls``; the same tests run on PostgreSQL (``test_drukarmy_news_postgres.py``).
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import update

import backend.app
from backend.app.models.drukarmy import DrukArmyTake
from backend.app.models.notification import NotificationProvider
from backend.app.models.notification_template import NotificationTemplate
from backend.app.models.project import Project
from backend.app.models.settings import Settings
from backend.app.models.telegram_chat import TelegramChat
from backend.app.models.user_notification import UserNotification
from backend.app.services import drukarmy_news, drukarmy_takes, notification_service as notification_module
from backend.app.services.notification_service import notification_service
from backend.tests.integration.test_drukarmy_calls import TAKES, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND, Kept, _both, kept  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, card, farm, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_SHIPPED = Path(backend.app.__file__).parent / "data" / "notification_templates_uk.json"
_ASKS = "потрібне рішення про кількість"
_ENDS = "взяття буде скасовано"


@pytest.fixture(autouse=True)
async def template(db_session):
    row = json.loads(_SHIPPED.read_text(encoding="utf-8"))["drukarmy_take"]
    db_session.add(NotificationTemplate(event_type="drukarmy_take", is_default=True, **row))
    await db_session.commit()
    notification_service.clear_template_cache()
    yield
    notification_service.clear_template_cache()


async def inbox(kept) -> list[UserNotification]:  # noqa: F811
    rows = await kept.farm.all(UserNotification)
    await kept.db.commit()
    return rows


async def headlines(kept) -> list[str]:  # noqa: F811
    return [row.title.removeprefix("ДрукАрмія: ") for row in await inbox(kept)]


async def words(kept) -> list[str]:  # noqa: F811
    """What each notice says, without the line about whose take it is."""
    return [row.message.split("\n", 1)[1] for row in await inbox(kept)]


async def answers(kept) -> None:  # noqa: F811
    """The person chose the order's number: PrintArmy has it now, and both sides stand at it."""
    kept.lands((await kept.quantities())[0])
    await kept.passes(ROUND)


# --- each once -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "now", "headline", "what"),
    [
        (
            "application",
            {"state": "accepted"},
            "перевірку пройдено",
            "Куратор прийняв зразок. Можна друкувати партію.",
        ),
        (
            "application",
            {"state": "rejected", "curator_comment": "Слабкі шари"},
            "зразок повернуто",
            "Причина куратора: Слабкі шари",
        ),
        (
            "application",
            {"state": "rejected"},
            "зразок повернуто",
            "Куратор повернув зразок без пояснення.",
        ),
        (
            "accepted",
            {"state": "cancelled", "reserved": 8, "shipped": 8, "printed": 8},
            "взяття скасовано",
            "До того відправлено: 8.",
        ),
        (
            "accepted",
            {"state": "fulfilled", "shipped": 8, "printed": 8},
            "взяття закрито",
            "Відправлено 8 з 20 узятих.",
        ),
    ],
    ids=["accepted", "rejected", "without a reason", "cancelled", "closed"],
)
async def test_a_new_state_is_told_once(kept, before, now, headline, what):  # noqa: F811
    await kept.of(state=before)
    kept.there.one(kept.number).update(now)
    await kept.passes(ROUND)
    (row,) = await inbox(kept)
    (order,) = await kept.farm.all(Project)
    assert (row.user_id, row.event_type, row.severity) == (kept.user.id, "drukarmy_take", "warning")
    assert row.title == f"ДрукАрмія: {headline}"
    assert row.message == f"Запит {(await kept.row()).request_id} · {order.name}\n{what}"
    assert row.extra_data == {"url": f"/projects/{kept.project}"}
    await kept.passes(ROUND)
    await kept.restarts()
    await kept.passes(2 * ROUND)
    assert len(await inbox(kept)) == 1


async def test_the_page_a_notice_opens_is_a_page_of_the_app():
    """An order's page is at ``/projects/<id>``: an address the app has no route for opens an empty page."""
    source = Path(notification_module.__file__).read_text("utf-8")
    body = source.split("async def on_drukarmy_take(")[1].split("\n    async def ")[0]
    ((root, name),) = re.findall(r'page = f"/([a-z-]+)/\{(\w+)\}"', body)
    assert name == "project_id"
    routes = (Path(backend.app.__file__).parents[2] / "frontend" / "src" / "App.tsx").read_text("utf-8")
    assert re.search(rf'path="{root}/:id"[^\n]*<OrderPage />', routes)


async def test_a_number_changed_there_is_told_once(kept):  # noqa: F811
    await kept.of()
    kept.lands(30)
    await kept.passes(ROUND)
    await kept.restarts()
    await kept.passes(2 * ROUND)
    assert await headlines(kept) == ["кількість змінено"]
    assert await words(kept) == ["Її змінили в ДрукАрмії, і рядок замовлення змінився слідом: 20 → 30."]


async def test_a_whole_take_shipped_is_no_news(kept):  # noqa: F811
    await kept.of()
    kept.there.ship(kept.number, 20)
    await kept.passes(ROUND)
    assert ((await kept.row()).da_state, await inbox(kept)) == ("fulfilled", [])


async def test_a_finished_take_added_to_passed_no_check(kept):  # noqa: F811
    await kept.of(ship=20)
    kept.there.put(kept.number, reserved=30)
    await kept.passes(ROUND)
    assert ((await kept.row()).da_state, await headlines(kept)) == ("accepted", ["кількість змінено"])


async def test_the_page_tells_what_it_reads_first(kept):  # noqa: F811
    await kept.of()
    kept.there.one(kept.number).update(state="cancelled", reserved=0)
    await kept.opens()
    assert await headlines(kept) == ["взяття скасовано"]
    await kept.passes(2 * ROUND)
    assert len(await inbox(kept)) == 1


async def test_our_own_refusal_is_no_news(kept):  # noqa: F811
    await kept.of()
    assert (await kept.farm.refuse(kept.number)).status_code == 204
    await kept.passes(2 * ROUND)
    assert (kept.there.one(kept.number)["state"], await inbox(kept)) == ("cancelled", [])


async def test_the_first_reading_is_no_news(kept):  # noqa: F811
    await kept.of()
    await kept.db.execute(update(DrukArmyTake).values(da_state=None, reserved=None, reports=None))
    await kept.db.commit()
    kept.there.one(kept.number)["state"] = "rejected"
    await kept.passes(2 * ROUND)
    assert ((await kept.row()).da_state, await inbox(kept)) == ("rejected", [])


# --- a question -------------------------------------------------------------------------------------


async def test_a_line_typed_in_three_steps_asks_once(kept):  # noqa: F811
    await kept.of()
    kept.lands(16)
    for quantity in (21, 22, 25):
        await kept.sets(quantity)
        await kept.opens()
    assert await inbox(kept) == []
    await kept.passes(2)
    assert await headlines(kept) == [_ASKS]
    said = "За ДрукАрмією тут має бути 16, а в замовленні 25. Виберіть на сторінці замовлення, що лишається."
    assert await words(kept) == [said]
    await kept.restarts()
    await kept.passes(2 * ROUND)
    assert len(await inbox(kept)) == 1


async def test_defects_are_no_part_of_the_question(kept):  # noqa: F811
    await kept.of(ship=10)
    kept.there.rate(kept.report, "mediocre", 8)
    await kept.read()
    kept.lands(16)
    await kept.sets(25)
    await kept.passes(ROUND)
    assert (await words(kept))[0].startswith("За ДрукАрмією тут має бути 18, а в замовленні 25.")


async def test_the_same_question_after_an_answer_is_news(kept):  # noqa: F811
    await kept.of()
    await kept.sets(25)
    await kept.passes(5)
    for printed in (12, 13):  # typed on a page that still holds the old taken number
        kept.there.type_printed(kept.number, printed, page=20)
        await kept.passes(2 * ROUND)
        assert (await headlines(kept)).count(_ASKS) == printed - 11
        await answers(kept)
    assert await headlines(kept) == [_ASKS, _ASKS]


async def test_a_line_that_refused_their_number_asks(kept):  # noqa: F811
    await kept.of()
    await kept.holds(8, issued=3)
    kept.lands(5)
    await kept.passes(ROUND)
    assert (await kept.row()).trouble is not None
    assert await headlines(kept) == [_ASKS]
    await kept.passes(2 * ROUND)
    assert len(await inbox(kept)) == 1


# --- standing still ----------------------------------------------------------------------------------


async def test_an_idle_take_is_told_once(kept):  # noqa: F811
    await kept.of(print_details={"print_weight": 600})
    begun = kept.there.clock.now
    await kept.lives(1.9)
    assert await inbox(kept) == []
    await kept.lives(0.9)
    assert await headlines(kept) == [_ENDS]
    day = f"{begun + timedelta(days=3):%d.%m.%Y}"
    assert (await words(kept))[0].startswith(
        f"ДрукАрмія не бачить роботи над ним і скасує його {day} або наступного дня."
    )
    await kept.lives(1.3)
    assert await headlines(kept) == [_ENDS, "взяття скасовано"]


async def test_an_idle_take_confirmed_there_is_told_again(kept):  # noqa: F811
    await kept.of(print_details={"print_weight": 600})
    await kept.lives(2.2)
    kept.there.put(kept.number, touch=True)
    await kept.lives(1.9)
    assert await headlines(kept) == [_ENDS]
    await kept.lives(0.3)
    assert await headlines(kept) == [_ENDS, _ENDS]


async def test_a_number_on_its_way_is_a_sign_of_work(kept):  # noqa: F811
    await kept.of(print_details={"print_weight": 600})
    kept.there.one(kept.number)["updated_at"] = (kept.there.clock.now - timedelta(days=2.5)).isoformat()
    await kept.sets(25)
    await kept.opens()
    await kept.passes(2)
    assert (kept.there.puts, await inbox(kept)) == ([{"reserved": 25}], [])


async def test_a_returned_take_is_not_cancelled_by_itself(kept):  # noqa: F811
    await kept.of(state="application", print_details={"print_weight": 600})
    kept.there.one(kept.number)["state"] = "rejected"
    await kept.lives(4)
    assert await headlines(kept) == ["зразок повернуто"]


async def test_a_completed_order_not_shipped_is_told(kept):  # noqa: F811
    await kept.of(print_details={"print_weight": 600})
    await kept.becomes("completed")
    await kept.lives(2.2)
    assert await headlines(kept) == [_ENDS]


async def test_a_take_in_work_that_nothing_may_be_sent_for_is_told(kept):  # noqa: F811
    await kept.of(print_details={"print_weight": 600})
    kept.there.scope = "user read:requests"
    await kept.prints(1, "printing")
    await kept.lives(2.2)
    assert (kept.there.puts, await headlines(kept)) == ([], [_ENDS])


async def test_a_take_in_work_ends_nowhere(kept):  # noqa: F811
    await kept.of(print_details={"print_weight": 200})
    await kept.prints(1, "printing")
    await kept.lives(4)
    assert await inbox(kept) == []


# --- the connection -----------------------------------------------------------------------------------


async def test_a_connection_that_ended_is_told_once(kept):  # noqa: F811
    await kept.of()
    kept.farm.shows(card(8))
    await kept.farm.order(kept.farm.taken_there(5, request=8, state="accepted"))
    kept.there.close_connection()
    await kept.passes(ROUND)
    assert await headlines(kept) == ["підключення скінчилося"]
    said = "BamDude більше не стежить за вашими взяттями. Підключіть ДрукАрмію знову в налаштуваннях."
    assert await words(kept) == [said]
    await kept.passes(2 * ROUND)
    await kept.restarts()
    await kept.passes(2 * ROUND)
    assert len(await inbox(kept)) == 1


async def test_a_connection_that_ended_under_a_changed_line_is_told(kept):  # noqa: F811
    await kept.of()
    await kept.sets(25)
    await kept.passes(1)
    kept.there.close_connection()
    await kept.passes(1)
    assert await headlines(kept) == ["підключення скінчилося"]


async def test_a_connection_that_ended_under_a_press_is_told_to_its_person(kept):  # noqa: F811
    await _both(kept)
    await kept.passes(ROUND)
    asked = await headlines(kept)
    pressed = {"side": "here", "ours": 25, "theirs": 30}
    hers, _ = await _make_user(kept.farm.client, username="hers", permissions=["orders:read", "orders:update"])
    kept.there.close_connection()
    assert (await kept.presses("here", hers)).json()["detail"]["error"] == "drukarmy_taker_disconnected"
    assert await headlines(kept) == [*asked, "підключення скінчилося"]
    # Nobody is asked for again with it, whoever presses.
    resp = await kept.farm.client.post(f"{API}/orders/{kept.project}/quantity", json=pressed)
    assert (resp.status_code, len(await inbox(kept))) == (409, len(asked) + 1)


async def test_who_pressed_reads_of_the_end_at_once(kept):  # noqa: F811
    await _both(kept)
    await kept.passes(ROUND)
    asked = await headlines(kept)
    kept.there.close_connection()
    assert (await kept.presses("here")).json()["detail"]["error"] == "drukarmy_taker_disconnected"
    assert await headlines(kept) == asked


# --- to whom ------------------------------------------------------------------------------------------


async def test_who_is_told(kept, monkeypatch):  # noqa: F811
    await _make_user(kept.farm.client, username="colleague", permissions=["orders:read", "notifications:inbox"])
    email = {"provider_type": "email", "enabled": True, "config": "{}"}
    bot = NotificationProvider(name="bot", provider_type="telegram", enabled=True, config='{"bot_token": "1:A"}')
    asked = NotificationProvider(name="asked", subscribed_events=["on_drukarmy_take"], **email)
    other = NotificationProvider(name="other", subscribed_events=["on_print_complete"], **email)
    kept.db.add_all([bot, asked, other])
    await kept.db.flush()
    group = kept.user.groups[0].id if kept.user.groups else None
    for chat_id, events in ((1, ["drukarmy_take"]), (2, ["print_complete"])):
        kept.db.add(
            TelegramChat(chat_id=chat_id, provider_id=bot.id, group_id=group, is_active=True, notify_events=events)
        )
    kept.db.add(Settings(key="external_url", value="https://farm.example/"))
    await kept.db.commit()
    mail, chat = AsyncMock(return_value=(True, "")), AsyncMock(return_value=(True, ""))
    monkeypatch.setattr(notification_service, "_send_email", mail)
    monkeypatch.setattr(notification_service, "_send_telegram", chat)
    await kept.of()
    kept.lands(30)
    await kept.passes(ROUND)
    assert {row.user_id for row in await inbox(kept)} == {kept.user.id}
    assert mail.await_count == 1
    assert [call.kwargs["chat_id"] for call in chat.await_args_list] == ["1"]
    assert f"https://farm.example/projects/{kept.project}" in str(chat.await_args)


async def test_a_failing_channel_does_not_stop_the_round(kept, monkeypatch):  # noqa: F811
    await kept.of()
    first, project = kept.number, kept.project
    kept.farm.shows(card(8))
    kept.number = kept.farm.taken_there(5, request=8, state="accepted")
    kept.project = (await kept.farm.order(kept.number))["project_id"]
    broken = AsyncMock(side_effect=RuntimeError("SECRET"))
    monkeypatch.setattr(notification_service, "on_drukarmy_take", broken)
    kept.there.put(first, reserved=30)
    kept.lands(6)
    await kept.passes(ROUND)
    assert (broken.await_count, await kept.quantities()) == (2, [6])
    kept.project = project
    assert await kept.quantities() == [30]


async def test_a_slow_channel_holds_nobody(kept, monkeypatch):  # noqa: F811
    await kept.of()
    held = []

    async def slow(*args, **kwargs) -> None:
        held.append(drukarmy_takes.lock(kept.number).locked())

    monkeypatch.setattr(notification_service, "on_drukarmy_take", slow)
    kept.lands(30)
    await kept.passes(ROUND)
    assert held == [False]


async def test_what_was_read_is_told_when_the_next_reading_fails(kept):  # noqa: F811
    await kept.of(state="application")
    await kept.prints(12)

    async def no_answer():
        raise httpx.ReadTimeout("SECRET")

    kept.there.before[f"GET {TAKES}/{kept.number}"] = no_answer
    kept.there.one(kept.number)["state"] = "accepted"
    await kept.passes(ROUND)
    assert (kept.there.puts, await headlines(kept)) == ([{"printed": 12}], ["перевірку пройдено"])


async def test_no_address_in_the_text(kept):  # noqa: F811
    await kept.of()
    request = kept.there.one(kept.number)["request"]
    request.update(delivery_address="SECRET street", contact_phone="SECRET phone", comment="SECRET")
    kept.lands(30)
    await kept.passes(ROUND)
    kept.there.one(kept.number).update(state="rejected", curator_comment="Слабкі шари")
    await kept.passes(ROUND)
    rows = await inbox(kept)
    assert len(rows) == 2 and "SECRET" not in " ".join(f"{row.title} {row.message} {row.extra_data}" for row in rows)


async def test_nothing_is_told_of_a_take_nobody_has(kept):  # noqa: F811
    """Without a person the inbox would be everybody's."""
    await kept.of()
    await kept.db.execute(update(DrukArmyTake).values(user_id=None))
    await kept.db.commit()
    await drukarmy_news.tell(kept.number, "changed", was=20, now=30)
    await drukarmy_news.tell(0, "changed", was=20, now=30)
    assert await inbox(kept) == []


async def test_an_answered_question_is_forgotten(kept):  # noqa: F811
    await kept.of()
    kept.lands(16)
    await kept.sets(25)
    await kept.passes(ROUND)
    assert (await kept.row()).told == {"asks": [25, 16]}
    await kept.sets(16)
    await kept.passes(ROUND)
    assert (await kept.row()).told == {}
