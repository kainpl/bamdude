"""What the order's page is told of its quality check, and what a person may do about it (spec drukarmy-quality, §1, §3,
§5, §7).

PrintArmy is the fake of ``test_drukarmy_calls``. The same tests run on PostgreSQL
(``test_drukarmy_check_api_postgres.py``).
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.archive import PrintArchive
from backend.app.models.drukarmy import DrukArmyPhoto, DrukArmyTake
from backend.app.models.group import Group
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.services import drukarmy_samples, drukarmy_sync, drukarmy_takes, drukarmy_videos
from backend.tests.integration.test_drukarmy_calls import TAKES, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_news import headlines, template  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_reports import LOST, ships  # noqa: F401
from backend.tests.integration.test_drukarmy_samples import COMMENT, SENT, Samples, s  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND
from backend.tests.integration.test_drukarmy_takes import API, farm, refused, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

READ, UPDATE = "orders:read", "orders:update"
NOT_NEEDED = "drukarmy_sample_not_needed"


@pytest.fixture(autouse=True)
def with_ffmpeg(monkeypatch):
    monkeypatch.setattr(drukarmy_videos, "available", lambda: True)


async def check(s: Samples, headers: dict | None = None) -> dict | None:  # noqa: F811
    """The section of the order's page, as this person sees it."""
    found = s.farm.said(await s.farm.client.get(f"{API}/orders/{s.project}", headers=headers))
    return found["check"] if found is not None else None


async def window(s: Samples, headers: dict | None = None) -> dict:  # noqa: F811
    return s.farm.said(await s.farm.client.get(f"{API}/orders/{s.project}/sample", headers=headers))


async def sends(s: Samples, photos: list[int], *, minutes: int | None = 95, comment: str = COMMENT, **how):  # noqa: F811
    """«Send», through the door."""
    body = {"photos": photos, "minutes": minutes, "comment": comment}
    resp = await s.farm.client.post(f"{API}/orders/{s.project}/samples", json=body, **how)
    if resp.status_code == 201:
        s.sample = resp.json()["sample_id"]
        await s.runs()
    return resp


async def does(s: Samples, what: str, **body):  # noqa: F811
    resp = await s.farm.client.post(f"{API}/samples/{s.sample}/{what}", **({"json": body} if body else {}))
    await s.runs()
    return resp


async def somebody(s: Samples, name: str, *permissions: str) -> dict:  # noqa: F811
    headers, _ = await _make_user(s.farm.client, username=name, permissions=list(permissions))
    return headers


async def printed_on(s: Samples, model: str) -> int:  # noqa: F811
    """A print of the order on a printer of this model."""
    printer = Printer(name=model, serial_number=f"SN{model}", ip_address="192.0.2.1", access_code="x", model=model)
    s.db.add(printer)
    await s.db.flush()
    row = PrintArchive(project_id=s.project, printer_id=printer.id, filename="п.3mf", file_path="", file_size=0)
    row.status, row.started_at = "completed", drukarmy_takes._now()
    s.db.add(row)
    await s.db.commit()
    return printer.id


# --- where it stands -----------------------------------------------------------------------------------


async def test_the_states_of_a_check(s):  # noqa: F811
    shown = await check(s)
    assert shown == {
        "state": "needed",
        "photos_there": 0,
        "videos_there": 0,
        "reasons": [],
        "words": None,
        "passed": False,
        "has_video": False,
        "at_least": 2,
        "sample": None,
        "earlier": [],
        "videos": "yes",
        "actions": ["send"],
    }
    photos = await s.photos(3)
    with s.offline():
        assert (await sends(s, photos)).status_code == 201
    shown = await check(s)
    assert (shown["state"], shown["actions"], shown["earlier"]) == ("going", [], [])
    sample = shown["sample"]
    assert (sample["state"], sample["minutes"], sample["comment"], sample["created_by"]) == (
        "waiting",
        95,
        COMMENT,
        "test_admin",
    )
    assert [(file["id"], file["arrived"], file["removable"]) for file in sample["files"]] == [
        (number, False, False) for number in photos
    ]
    assert (sample["reason"], sample["going"], sample["actions"]) == (
        "ДрукАрмія не відповіла. Спробуйте пізніше.",
        None,
        ["retry", "change", "drop"],
    )

    assert (await does(s, "retry")).status_code == 204
    shown = await check(s)
    assert (shown["state"], shown["photos_there"], shown["at_least"], shown["actions"]) == ("curator", 3, 1, ["more"])
    sample = shown["sample"]
    assert (sample["id"], sample["state"], sample["verdict"], sample["actions"]) == (s.sample, "there", None, [])
    assert {file["arrived"] for file in sample["files"]} == {True}

    s.answers("rejected", words="Підсушіть пластик")
    await s.passes(ROUND)
    shown = await check(s)
    assert (shown["state"], shown["words"], shown["at_least"], shown["actions"]) == (
        "rejected",
        "Підсушіть пластик",
        2,
        ["send"],
    )
    assert (shown["sample"]["id"], shown["sample"]["verdict"], shown["earlier"]) == (sample["id"], "rejected", [])
    assert shown["sample"]["answered_at"] is not None

    first = s.sample
    with s.offline():
        await sends(s, await s.photos(2))
    shown = await check(s)
    assert (shown["state"], shown["reasons"], shown["words"]) == ("going", [], None)
    assert [(one["id"], one["words"]) for one in shown["earlier"]] == [(first, "Підсушіть пластик")]
    await does(s, "retry")
    shown = await check(s)
    assert (shown["state"], shown["reasons"], shown["words"]) == ("curator", [], None)

    s.answers("accepted", words="Чудово")
    await s.passes(ROUND)
    shown = await check(s)
    assert (shown["state"], shown["actions"], shown["sample"]["words"]) == ("accepted", [], "Чудово")
    assert [one["id"] for one in shown["earlier"]] == [first]


def sees_it_go(s: Samples) -> list[tuple]:  # noqa: F811
    """What the page says of it at every step."""
    seen = []

    async def looks():
        sample = (await check(s))["sample"]
        seen.append((sample["going"], sample["number"], sample["of"], sample["actions"]))

    s.there.before[f"PUT {TAKES}/{s.number}"] = looks
    s.there.before[SENT] = looks
    return seen


MAY = ["change", "drop"]


async def test_what_is_going_now(s):  # noqa: F811
    """Seen in the middle of it: the time and the comment, the video, each of the photos."""
    seen = sees_it_go(s)
    await sends(s, [*await s.photos(2), await s.video()])
    assert seen == [
        ("fields", None, None, MAY),
        ("video", None, None, MAY),
        ("photo", 1, 2, MAY),
        ("photo", 2, 2, MAY),
    ]


async def test_what_lay_there_is_not_going(s):  # noqa: F811
    """A video of a test print that was given up got there all the same: it does not go again."""
    photos, video = await s.photos(2), await s.video()
    s.there.hand_in(s.number, (await s.db.get(DrukArmyPhoto, video)).stored_name)
    await s.db.commit()
    await s.passes(ROUND)
    seen = sees_it_go(s)
    await sends(s, [*photos, video])
    assert seen == [("fields", None, None, MAY), ("photo", 1, 2, MAY), ("photo", 2, 2, MAY)]


async def test_a_file_nobody_answered_about(s):  # noqa: F811
    """For some minutes nothing goes, and the page says what it waits for."""
    s.there.file_answers = [(LOST, False)]
    await sends(s, await s.photos(2))
    sample = (await check(s))["sample"]
    assert (sample["going"], sample["number"], sample["reason"], sample["actions"]) == ("answer", None, None, MAY)


async def test_read_while_the_last_file_gets_there(s, monkeypatch):  # noqa: F811
    """The page is told of one moment: nothing asks again once the test print is with the curator, so photos counted
    a moment too early would stay short."""
    with s.offline():
        assert (await sends(s, await s.photos(3))).status_code == 201
    put_together, meanwhile = drukarmy_takes.block, [does]

    async def slowly(*args, **how):
        if meanwhile:
            s.there.clock.forward(1)
            assert (await meanwhile.pop()(s, "retry")).status_code == 204
        return await put_together(*args, **how)

    monkeypatch.setattr(drukarmy_takes, "block", slowly)
    shown = await check(s)
    assert (shown["state"], shown["photos_there"], shown["actions"]) == ("curator", 3, ["more"])
    assert shown["sample"]["state"] == "there"


async def test_it_waits_for_its_video(s):  # noqa: F811
    await sends(s, [*await s.photos(2), await s.video("processing")])
    shown = await check(s)
    sample = shown["sample"]
    assert (shown["state"], sample["waits_for_video"], sample["going"], sample["actions"]) == (
        "going",
        True,
        None,
        ["change", "drop"],
    )
    assert sample["files"][-1]["video"]["state"] == "processing"


async def test_reasons_with_their_articles(s):  # noqa: F811
    await sends(s, await s.photos(2))
    reasons = [
        {
            "id": 7,
            "value": "Волосіння",
            "reason_uk": "Волосіння",
            "reason_en": "Stringing",
            "article_uk_url": "/school/volosinnya",
            "article_en_url": None,
        },
        {"id": 8, "value": "Погано прибрані підтримки"},
    ]
    s.answers("rejected", reasons=reasons)
    await s.passes(ROUND)
    told = [
        {
            "text": {"uk": "Волосіння", "en": "Stringing"},
            "article": {"uk": "https://app.drukarmy.org.ua/school/volosinnya", "en": None},
        },
        {
            "text": {"uk": "Погано прибрані підтримки", "en": "Погано прибрані підтримки"},
            "article": {"uk": None, "en": None},
        },
    ]
    shown = await check(s)
    assert (shown["reasons"], shown["sample"]["reasons"], shown["words"]) == (told, told, None)


async def test_earlier_tries(s):  # noqa: F811
    """What did not go is with its own try, marked; an answer without words repeats no old ones."""
    s.after(2, lambda: s.answers("rejected", words="Підсушіть пластик"))
    await sends(s, await s.photos(3), comment="Перша")
    await sends(s, await s.photos(2), comment="Друга")
    s.answers("rejected")
    await s.passes(ROUND)
    shown = await check(s)
    assert (shown["state"], shown["words"], shown["sample"]["comment"]) == ("rejected", None, "Друга")
    (earlier,) = shown["earlier"]
    assert (earlier["state"], earlier["comment"], earlier["words"], earlier["verdict"]) == (
        "ended",
        "Перша",
        "Підсушіть пластик",
        "rejected",
    )
    assert [file["arrived"] for file in earlier["files"]] == [True, True, False]
    assert (earlier["reasons"][0]["text"]["uk"], earlier["actions"]) == ("Слабкі шари", [])


async def test_the_curator_has_this_try_before_them(s):  # noqa: F811
    """What they returned stays at PrintArmy, and is not counted with the new kit."""
    await sends(s, [*await s.photos(3), await s.video()])
    assert ((shown := await check(s))["photos_there"], shown["videos_there"]) == (3, 1)
    s.answers("rejected", words="Підсушіть пластик")
    await s.passes(ROUND)
    await sends(s, await s.photos(2), comment="Друга")
    shown = await check(s)
    assert (shown["state"], shown["photos_there"], shown["videos_there"]) == ("curator", 2, 0)
    await sends(s, await s.photos(1), comment="Друга")
    shown = await check(s)
    assert (shown["photos_there"], shown["at_least"], len(shown["earlier"])) == (3, 1, 1)


async def test_handed_in_on_the_site(s):  # noqa: F811
    for name in ("1.jpg", "2.jpg", "3.jpg"):
        s.there.hand_in(s.number, name)
    s.there.hand_in(s.number, "4.mp4", "video/mp4")
    await s.read()
    shown = await check(s)
    assert (shown["state"], shown["photos_there"], shown["videos_there"]) == ("curator", 3, 1)
    assert (shown["sample"], shown["at_least"], shown["actions"]) == (None, 1, ["more"])
    await sends(s, await s.photos(1))  # the rest of it from here
    shown = await check(s)
    assert (shown["photos_there"], shown["sample"]["verdict"], shown["earlier"]) == (4, None, [])
    s.answers("rejected")
    await s.passes(ROUND)
    # Another one on the site, and returned for something else: that is not what ours was returned for.
    s.there.hand_in(s.number, "5.jpg")
    await s.passes(ROUND)
    shown = await check(s)
    assert (shown["state"], shown["sample"], len(shown["earlier"])) == ("curator", None, 1)
    s.answers("rejected", reasons=[{"id": 9, "value": "Подряпини"}])
    await s.passes(ROUND)
    shown = await check(s)
    assert (shown["reasons"][0]["text"]["uk"], shown["sample"], len(shown["earlier"])) == ("Подряпини", None, 1)
    # A new order of the same take knows what is there.
    await s.farm.client.delete(f"/api/v1/projects/{s.project}")
    s.project = (await s.farm.order(s.number))["project_id"]
    shown = await check(s)
    assert (shown["state"], shown["photos_there"], shown["earlier"]) == ("rejected", 5, [])


async def test_returned_while_the_product_is_passed(s):  # noqa: F811
    """One of two returned takes was accepted after a new sample: the other opens with one photo."""
    await sends(s, await s.photos(2))
    s.answers("rejected")
    await s.passes(ROUND)
    first = s.number
    await s.of(state="application")
    await sends(s, await s.photos(2))
    s.answers("accepted")
    await s.passes(ROUND)
    s.number, s.project = first, (await s.farm.all(DrukArmyTake, DrukArmyTake.da_id == first))[0].project_id
    await s.db.commit()
    shown = await check(s)
    assert (shown["state"], shown["passed"], shown["at_least"], shown["actions"]) == ("rejected", True, 1, ["send"])
    assert (await window(s))["passed"] is True
    assert (await sends(s, await s.photos(1))).status_code == 201
    shown = await check(s)  # no curator had to look
    assert (shown["state"], shown["sample"]["verdict"], len(shown["earlier"])) == ("accepted", "accepted", 1)


async def test_no_check_no_section(s):  # noqa: F811
    await s.of()
    assert await check(s) is None  # nobody checks who took it
    plain = (await s.farm.client.post("/api/v1/projects/", json={"name": "Звичайне"})).json()["id"]
    s.project = plain
    assert await check(s) is None


async def test_what_is_over(s):  # noqa: F811
    await sends(s, await s.photos(2))
    s.there.one(s.number)["state"] = "cancelled"
    await s.read()
    shown = await check(s)
    assert (shown["state"], shown["actions"], shown["sample"], len(shown["earlier"])) == ("over", [], None, 1)
    await s.of(state="application")
    s.there.one(s.number)["state"] = "cancelled"
    await s.read()
    assert await check(s) is None  # nothing was shown to anybody


async def test_accepted_by_another_take(s):  # noqa: F811
    """Nothing of ours went: its files can be free again."""
    first = s.number
    await sends(s, await s.photos(2))
    await s.of(state="application")
    photos = await s.photos(2)
    with s.offline():
        await sends(s, photos)
    s.there.answer(first, "accepted")
    await s.passes(6)
    shown = await check(s)
    assert (shown["state"], shown["sample"], shown["actions"]) == ("accepted", None, [])
    (left,) = shown["earlier"]
    assert (left["state"], left["verdict"], left["actions"]) == ("ended", None, ["drop"])
    assert (await does(s, "drop")).status_code == 204
    assert await check(s) is None


async def test_a_closed_order(s):  # noqa: F811
    await s.becomes("completed")
    assert ((await check(s))["state"], (await check(s))["actions"]) == ("needed", [])


@pytest.mark.parametrize("videos", ["full", "unavailable"])
async def test_no_video_may_be_added(s, monkeypatch, videos):  # noqa: F811
    if videos == "full":
        for _ in range(3):
            await s.video()
    else:
        monkeypatch.setattr(drukarmy_videos, "available", lambda: False)
    assert (await check(s))["videos"] == videos


async def test_after_a_restore(s):  # noqa: F811
    """It was cut off by it: nothing goes by itself, and its person may press."""
    await s.presses_sample(2)
    await s.held()
    shown = (await check(s))["sample"]
    assert (shown["going"], shown["reason"], shown["actions"]) == (None, None, ["retry", "change", "drop"])
    await does(s, "retry")
    assert (await check(s))["state"] == "curator"


async def test_who_took_it_is_not_connected(s):  # noqa: F811
    await s.presses_sample(2)
    await s.farm.client.post(f"{API}/disconnect")
    shown = (await check(s))["sample"]
    assert (shown["going"], shown["actions"]) == (None, ["change", "drop"])


# --- the window --------------------------------------------------------------------------------------------


async def test_the_window_reads_the_take(s):  # noqa: F811
    colleague = await somebody(s, "colleague", READ, UPDATE)
    empty = await window(s, colleague)
    assert empty == {
        "not_read": None,
        "comment": "",
        "minutes": None,
        "passed": False,
        "at_least": 2,
        "printer": None,
    }
    s.there.one(s.number).update(time_to_print=70, quality_check_comment="З сайту")
    await printed_on(s, "P1S")
    await printed_on(s, "X1C")
    shown = await window(s, colleague)
    assert (shown["comment"], shown["minutes"], shown["printer"]) == ("З сайту", 70, "Bambu Lab X1 Carbon")
    resp = await sends(s, await s.photos(2), headers=colleague)
    assert resp.status_code == 201
    sample = (await check(s))["sample"]
    assert (sample["state"], sample["created_by"]) == ("there", "colleague")  # with the connection of who took it


async def test_the_window_learns_of_an_answer(s):  # noqa: F811
    """Somebody has handed it in on the site, and it was accepted: the window says so, and its person is told."""
    s.there.hand_in(s.number, "site.jpg")
    await s.read()
    s.answers("accepted")
    refused(await s.farm.client.get(f"{API}/orders/{s.project}/sample"), 409, NOT_NEEDED)
    assert await headlines(s) == ["перевірку пройдено"]
    assert await check(s) is None
    refused(await sends(s, await s.photos(2)), 409, NOT_NEEDED)


async def test_the_window_without_an_answer(s):  # noqa: F811
    s.there.one(s.number).update(time_to_print=70, quality_check_comment="З сайту")
    await s.read()
    photos = await s.photos(2)
    with s.offline():
        shown = await window(s)
        assert (shown["not_read"], shown["comment"], shown["minutes"]) == ("no_answer", "З сайту", 70)
        assert (await sends(s, photos)).status_code == 201
    await s.passes(6)
    assert (await check(s))["state"] == "curator"


async def test_the_window_after_a_restore(s):  # noqa: F811
    await s.held()
    s.reads()
    assert (await window(s))["not_read"] == "held"
    assert s.reads() == []


async def test_the_window_without_a_connection(s):  # noqa: F811
    """Whoever took it has to connect again: PrintArmy was not asked, and the sample waits for them."""
    await s.farm.client.post(f"{API}/disconnect")
    assert (await window(s))["not_read"] == "disconnected"


async def test_the_window_when_the_connection_ends(s):  # noqa: F811
    """PrintArmy says so itself, while the window is being opened."""
    s.there.close_connection()
    assert (await window(s))["not_read"] == "disconnected"


async def test_the_window_while_a_video_goes(s):  # noqa: F811
    """It goes for minutes, and the take was read before it: nobody waits."""
    found = []

    async def looks():
        found.append((await window(s))["not_read"])

    s.there.before[SENT] = looks
    await sends(s, [*await s.photos(2), await s.video()])
    assert set(found) == {None}


# --- what a person may do --------------------------------------------------------------------------------


async def test_changed(s):  # noqa: F811
    s.there.file_answers = [(None, True), (s.there.refused_field("quality_checks", "invalid", "не підходить"), False)]
    photos = await s.photos(3)
    await sends(s, photos)
    sample = (await check(s))["sample"]
    assert (sample["state"], sample["actions"]) == ("refused", ["retry", "change", "drop"])
    assert "не підходить" in sample["reason"]
    resp = await does(s, "change", photos=photos[:2], minutes=80, comment="Інакше")
    assert resp.status_code == 204, resp.text
    sample = (await check(s))["sample"]
    assert (sample["state"], sample["minutes"], sample["comment"], len(sample["files"])) == ("there", 80, "Інакше", 2)
    refused(await does(s, "retry"), 409, "drukarmy_sample_changed")
    refused(await does(s, "drop"), 409, "drukarmy_sample_changed")


async def test_pressed_twice(s):  # noqa: F811
    photos = await s.photos(4)
    with s.offline():
        assert (await sends(s, photos[:2])).status_code == 201
        refused(await sends(s, photos[2:]), 409, "drukarmy_sample_on_its_way")


async def test_who_may_what(s):  # noqa: F811
    photos = await s.photos(2)
    with s.offline():
        await sends(s, photos)
    reader, stranger = await somebody(s, "reader", READ), await somebody(s, "stranger", "archives:read_all")
    shown = await check(s, reader)
    assert (shown["state"], shown["actions"], shown["sample"]["actions"]) == ("going", [], [])
    assert [file["id"] for file in shown["sample"]["files"]] == photos
    doors = [("GET", f"{API}/orders/{s.project}/sample", None)]
    doors += [("POST", f"{API}/orders/{s.project}/samples", {"photos": photos})]
    doors += [("POST", f"{API}/samples/{s.sample}/{what}", {"photos": photos}) for what in ("retry", "change", "drop")]
    for who in (reader, stranger):
        for method, url, body in doors:
            assert (await s.farm.client.request(method, url, json=body, headers=who)).status_code == 403, url
    raw, hashed, prefix = generate_api_key()
    me = await s.db.scalar(select(User).where(User.username == "test_admin"))
    owner = {"user_id": me.id, "owner_identity": me.account_identity, "contract_version": 1}
    rights = {"can_access_cloud": True, "can_read_status": True, "can_control_printer": True}
    s.db.add(APIKey(name="k", key_hash=hashed, key_prefix=prefix, enabled=True, **owner, **rights))
    await s.db.commit()
    for method, url, body in doors:
        request = s.farm.client.build_request(method, url, json=body)
        request.headers.pop("Authorization", None)
        request.headers["X-API-Key"] = raw
        assert (await s.farm.client.send(request)).status_code == 403, url
    assert (await check(s))["state"] == "going"


async def test_a_printer_out_of_reach_is_not_named(s):  # noqa: F811
    near, far = await printed_on(s, "P1S"), await printed_on(s, "X1C")
    colleague = await somebody(s, "colleague", READ, UPDATE)
    assert (await window(s, colleague))["printer"] == "Bambu Lab X1 Carbon"
    group = await s.db.scalar(select(Group.id).where(Group.name == "fo_colleague"))
    await s.db.commit()
    picked = {"restrict_printers": True, "printer_ids": [near]}
    s.farm.said(await s.farm.client.patch(f"/api/v1/groups/{group}", json=picked))
    assert ((await window(s, colleague))["printer"], near != far) == ("Bambu Lab P1S", True)


async def test_nothing_is_there(s):  # noqa: F811
    for what in ("retry", "drop"):
        assert (await s.farm.client.post(f"{API}/samples/999/{what}")).status_code == 404
    assert (await s.farm.client.get(f"{API}/orders/999/sample")).status_code == 404


async def test_the_two_homes_agree(s):  # noqa: F811
    """What the page offers is what the press takes: the same floor, whatever is there."""
    for there, needed in ((0, 2), (1, 1)):
        for number in range(there):
            s.there.hand_in(s.number, f"{number}.jpg")
        await s.read()
        assert (await check(s))["at_least"] == needed
        photos = await s.photos(needed)
        short = await sends(s, photos[1:])
        assert short.status_code == 422, short.text
    assert await drukarmy_samples.on_the_way(s.db, s.number) is None
    assert not drukarmy_sync.sync_runtime.sends_sample(s.number)
