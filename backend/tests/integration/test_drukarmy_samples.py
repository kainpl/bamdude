"""A test print goes to PrintArmy's curator, and is answered (spec drukarmy-quality, §2, §3, §6).

The press writes an intent; its files go one by one afterwards, the take read before each of them, and a file
goes once: it is looked for there by its name before it goes again. PrintArmy is the fake of
``test_drukarmy_calls``. The same tests run on PostgreSQL (``test_drukarmy_samples_postgres.py``).
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update

from backend.app.models.drukarmy import DrukArmyPhoto, DrukArmySample, DrukArmyTake
from backend.app.models.group import Group
from backend.app.models.project import Project
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.schemas.drukarmy_sample import DrukArmySampleIn
from backend.app.services import (
    drukarmy_photos,
    drukarmy_restore,
    drukarmy_samples,
    drukarmy_sync,
    drukarmy_takes,
)
from backend.app.services.drukarmy_connection import code_of
from backend.tests.integration.test_drukarmy_calls import FILES, TAKES, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_news import headlines, template, words  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_photos import left
from backend.tests.integration.test_drukarmy_reports import LOST, SHIPS, Ships, ships  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND
from backend.tests.integration.test_drukarmy_takes import API, farm, refused, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

COMMENT = "Принтер: Bambu Lab P1S"
SENT = f"POST {FILES}"


class Samples(Ships):
    """A take whose curator waits for a test print, and the window that sends one."""

    sample = 0  # the last one

    async def passes(self, minutes: int) -> None:
        for _ in range(minutes):
            await super().passes(1)
            await self.runs()

    async def video(self, state: str = "ready") -> int:
        """A video of the order, as its processing leaves it."""
        name = f"{uuid4().hex}.mp4"
        if state == "ready":
            (drukarmy_photos.photos_root() / name).write_bytes(b"MP4")
        row = DrukArmyPhoto(project_id=self.project, stored_name=name, width=720, height=1280, video=state, seconds=42)
        self.db.add(row)
        await self.db.flush()
        number = row.id
        await self.db.commit()
        return number

    async def presses_sample(
        self,
        photos: int | list[int] = 2,
        *,
        minutes: int | None = 95,
        comment: str = COMMENT,
        actor: User | None = None,
    ) -> int:
        """«Send»: it is written down, and not looked after yet."""
        photos = await self.photos(photos) if isinstance(photos, int) else photos
        data = DrukArmySampleIn(photos=photos, minutes=minutes, comment=comment)
        try:
            self.sample = await drukarmy_sync.press_sample(self.db, self.project, data, actor=actor or self.user)
        finally:
            await self.db.rollback()
            await self.db.refresh(self.user)
        return self.sample

    async def shows(self, photos: int | list[int] = 2, **how) -> int:
        number = await self.presses_sample(photos, **how)
        await self.hurries()
        return number

    async def hurries(self) -> None:
        await drukarmy_sync.hurry_sample(self.db, self.sample)
        await self.runs()

    # --- what is here ---
    async def samples(self) -> list[DrukArmySample]:
        found = await self.farm.all(DrukArmySample)
        await self.db.commit()
        return sorted(found, key=lambda row: row.id)

    async def last(self) -> DrukArmySample:
        return (await self.samples())[-1]

    async def verdicts(self) -> list[tuple[str, str | None]]:
        return [(row.state, row.verdict) for row in await self.samples()]

    async def whose(self) -> list[tuple[int | None, bool]]:
        """Every photo and video: its sample, and whether it is there."""
        rows = await self.farm.all(DrukArmyPhoto)
        await self.db.commit()
        return [(row.sample_id, row.arrived) for row in sorted(rows, key=lambda row: row.id)]

    async def held(self) -> None:
        self.db.add(Settings(key=drukarmy_restore.HELD, value="true"))
        await self.db.commit()

    async def released(self) -> None:
        await self.db.execute(delete(Settings).where(Settings.key == drukarmy_restore.HELD))
        await self.db.commit()

    # --- what is there ---
    def names(self) -> list[str]:
        return self.there.names(self.number)

    def tries(self) -> int:
        return len(self.there.file_posts)

    def answers(self, verdict: str, **said) -> None:
        self.there.answer(self.number, verdict, **said)

    def after(self, count: int, then) -> None:
        """Something happens there when so many files of a test print were kept."""
        keep = self.there.hand_in

        def hand_in(*said, **how):
            row = keep(*said, **how)
            if len(self.names()) == count:
                then()
            return row

        self.there.hand_in = hand_in


@pytest.fixture
async def s(ships, monkeypatch) -> Samples:  # noqa: F811
    """The same farm with a take that waits for its curator."""
    s = Samples(ships.farm, ships.user)
    s.runtime, s.answered = ships.runtime, ships.answered
    restarts = ships.restarts

    async def restarted():
        await restarts()
        s.runtime = ships.runtime

    s.restarts, newest = restarted, drukarmy_takes.newest

    async def listed(*asked):
        """A sample goes beside the list of a round: what is read after that was asked for is later than it."""
        s.there.clock.forward(0.001)
        return await newest(*asked)

    monkeypatch.setattr(drukarmy_takes, "newest", listed)
    await s.of(state="application")
    drukarmy_photos.photos_root().mkdir(parents=True, exist_ok=True)
    return s


# --- it goes --------------------------------------------------------------------------------------


async def test_a_sample_goes_whole(s):
    photos, video, before = await s.photos(2), await s.video(), []

    async def sees():
        before.append(list(s.there.puts))

    s.there.before[SENT] = sees
    await s.shows([*photos, video])
    (take, name, kind, content), *pictures = s.there.file_posts
    assert (take, name.endswith(".mp4"), kind, content) == (s.number, True, "video/mp4", b"MP4")
    assert [kind for _, _, kind, _ in pictures] == ["image/jpeg", "image/jpeg"]
    said = {"time_to_print": 95, "quality_check_comment": COMMENT}
    assert (s.there.puts, before) == ([said], [[said]] * 3)
    assert (await s.verdicts(), {there for _, there in await s.whose()}) == ([("there", None)], {True})
    row = await s.last()
    assert (row.created_by_id, row.rejected_then, row.known, row.sent_at) == (s.user.id, False, [], None)
    await s.passes(2 * ROUND)
    assert (s.tries(), len(s.names()), s.there.puts) == (3, 3, [said])


async def test_the_take_is_read_before_every_file(s):
    await s.presses_sample(2)
    s.reads()
    await s.hurries()
    take = f"/{s.number}"  # the second one is the write of the time and the comment
    assert s.reads() == [take, take, take, FILES, take, FILES, take]


async def test_what_is_there_already_is_not_written_again(s):
    s.there.one(s.number).update(time_to_print=95, quality_check_comment=COMMENT)
    await s.shows(2)
    assert (s.there.puts, await s.verdicts()) == ([], [("there", None)])


async def test_without_a_time(s):
    await s.shows(2, minutes=None, comment="")
    assert s.there.puts == []  # nothing is there, and nothing is said
    s.there.one(s.number).update(quality_check_comment="старе")
    await s.shows(1, minutes=None, comment="")
    assert s.there.puts == [{"quality_check_comment": ""}]


@pytest.mark.parametrize("kept", [True, False])
async def test_the_answer_to_the_words_is_lost(s, kept):
    s.there.lost, s.there.recorded = LOST, kept
    await s.shows(2)
    assert (len(s.there.puts), s.tries()) == (1, 2 if kept else 0)
    await s.passes(6)
    assert (len(s.there.puts), s.tries(), await s.verdicts()) == (1 if kept else 2, 2, [("there", None)])


async def test_an_answer_lost_after_the_file_was_kept(s):
    s.there.file_answers = [(LOST, True)]
    await s.shows(2)
    assert (s.tries(), len(set(s.names())), await s.verdicts()) == (2, 2, [("there", None)])


async def test_an_answer_lost_before_it(s):
    s.there.file_answers = [(LOST, False)]
    await s.shows(2)
    row = await s.last()
    assert (s.tries(), row.state, row.sent_at is not None) == (1, "waiting", True)
    await s.passes(4)
    assert s.tries() == 1
    await s.passes(2)
    assert (s.tries(), len(s.names()), await s.verdicts()) == (3, 2, [("there", None)])


@pytest.mark.parametrize("kept", [True, False])
async def test_a_restart_in_the_middle(s, kept):
    async def cut():
        del s.there.before[SENT]
        if kept:
            (photo, *_) = await s.farm.all(DrukArmyPhoto)
            s.there.hand_in(s.number, photo.stored_name)
        raise asyncio.CancelledError

    s.there.before[SENT] = cut
    await s.shows(2)
    await s.restarts()
    assert (await s.last()).sent_at is not None
    await s.passes(6)
    assert (len(s.names()), len(set(s.names())), await s.verdicts()) == (2, 2, [("there", None)])


async def test_offline(s):
    with s.offline():
        await s.shows(2)
        row = await s.last()
        assert (row.state, row.reason, row.sent_at) == ("waiting", "PrintArmy did not answer. Try again later.", None)
        await s.passes(20)
        assert await headlines(s) == []
        await s.passes(50)
        assert await headlines(s) == ["зразок не надіслано"]
    await s.passes(6)
    assert (len(s.names()), await s.verdicts(), len(await headlines(s))) == (2, [("there", None)], 1)
    assert (await s.last()).reason is None


async def test_a_list_that_was_asked_before_it_went(s, monkeypatch):
    """The round's list of takes is looked at once the sample is there: it says nothing of it, and takes nothing
    away from what was read since."""
    with s.offline():
        await s.shows(2)
    newest = drukarmy_takes.newest

    async def slow(*asked):
        found = await newest(*asked)
        await s.runs()
        return found

    monkeypatch.setattr(drukarmy_takes, "newest", slow)
    await s.passes(6)
    assert await s.verdicts() == [("there", None)]
    assert len((await s.row()).quality["files"]) == 2


# --- the curator answers meanwhile ------------------------------------------------------------------


async def test_accepted_after_the_second_photo(s):
    s.after(2, lambda: s.answers("accepted", words="Чудово"))
    await s.shows(3)
    assert (s.tries(), len(s.names()), len(s.there.passed)) == (2, 2, 1)
    row = await s.last()
    assert (row.state, row.verdict, row.words, row.answered_at is not None) == ("ended", "accepted", "Чудово", True)
    assert [there for _, there in await s.whose()] == [True, True, False]
    await s.passes(2 * ROUND)
    assert s.tries() == 2


async def test_returned_after_the_second_photo(s):
    s.after(2, lambda: s.answers("rejected", words="Підсушіть пластик"))
    await s.shows(3)
    row = await s.last()
    assert (s.tries(), row.state, row.verdict, row.words) == (2, "ended", "rejected", "Підсушіть пластик")
    assert [reason["text"]["uk"] for reason in row.reasons] == ["Слабкі шари"]
    # What did not go stays with its own try: in the next one it would be of a kit that failed.
    *_, third = await s.farm.all(DrukArmyPhoto)
    assert (third.sample_id, third.arrived) == (row.id, False)
    with pytest.raises(HTTPException, match="404"):
        await s.presses_sample([third.id, *await s.photos(2)])


async def test_a_new_sample_for_a_returned_take(s):
    first = await s.shows(2)
    s.answers("rejected", words="Підсушіть пластик")
    await s.passes(ROUND)
    assert await s.verdicts() == [("there", "rejected")]
    second = await s.shows(2)
    assert (second != first, len(s.names())) == (True, 4)
    assert await s.verdicts() == [("there", "rejected"), ("there", None)]
    assert s.there.one(s.number)["state"] == "application"
    await s.passes(ROUND)
    assert (await s.last()).verdict is None
    s.answers("rejected")  # without a word, and the old ones are still there
    await s.passes(ROUND)
    old, new = await s.samples()
    assert (old.words, new.verdict, new.words) == ("Підсушіть пластик", "rejected", None)
    first, second = await words(s)
    assert ("Підсушіть пластик" in first, "Підсушіть" in second, "Слабкі шари" in second) == (True, False, True)


async def test_returned_before_it_was_pressed_and_never_read(s):
    """A take returned before BamDude knew how to read the check: what is there was there then."""
    s.there.hand_in(s.number, "site.jpg")
    s.answers("rejected", words="Старе")
    await s.read()
    await s.db.execute(update(DrukArmyTake).values(quality=None))
    await s.db.commit()
    await s.shows(2)
    row = await s.last()
    assert (len(s.names()), row.state, len(row.known), row.words_then) == (3, "there", 1, "Старе")


async def test_more_photos_join_the_sample(s):
    first = await s.shows(2)
    assert (await s.shows(1, comment="Ще один ракурс"), len(s.names())) == (first, 3)
    assert await s.verdicts() == [("there", None)]
    assert s.there.one(s.number)["quality_check_comment"] == "Ще один ракурс"
    with s.offline():
        await s.shows(1)
    s.answers("rejected")
    await s.passes(6)
    assert (len(s.names()), await s.verdicts()) == (3, [("ended", "rejected")])


async def test_what_was_given_up_does_not_join(s):
    """The files left behind stay so: the next ones are a sample of their own."""
    s.there.file_answers = [(None, True), (s.there.error(400, "bad_request"), False)]
    first = await s.shows(2)
    await drukarmy_samples.drop(s.db, first)
    second = await s.shows(1)
    assert (second != first, len(s.names())) == (True, 2)
    assert await s.verdicts() == [("there", None), ("there", None)]
    s.answers("rejected")
    await s.passes(ROUND)
    assert await s.verdicts() == [("there", None), ("there", "rejected")]


async def test_handed_in_on_the_site_first(s):
    s.there.hand_in(s.number, "site.jpg")
    await s.read()
    await s.shows(1)
    assert (len(s.names()), (await s.last()).known) == (2, [1])
    s.answers("rejected", words="Підсушіть пластик")
    await s.passes(ROUND)
    # A returned take that the same kit was shown to on the site, and returned again, after the press.
    with s.offline():
        await s.shows(2)
    s.there.hand_in(s.number, "site-2.jpg")
    s.answers("rejected")
    await s.passes(6)
    assert (len(s.names()), await s.verdicts()) == (3, [("there", "rejected"), ("ended", None)])


async def test_two_takes_of_one_product(s):
    first, project = s.number, s.project
    await s.shows(2)
    await s.of(state="application")
    with s.offline():
        await s.shows(2)
    s.there.answer(first, "accepted")
    await s.passes(6)
    assert (s.there.names(s.number), len(s.there.names(first))) == ([], 2)
    assert (await s.verdicts(), project != s.project) == ([("there", "accepted"), ("ended", None)], True)


# --- it stops -----------------------------------------------------------------------------------------


async def test_refused_for_good_waits_for_its_person(s):
    s.there.file_answers = [(None, True), (s.there.refused_field("quality_checks", "invalid", "не підходить"), False)]
    await s.shows(2)
    row = await s.last()
    assert (s.tries(), row.state, row.sent_at) == (2, "refused", None)
    assert row.reason.startswith("PrintArmy did not accept this test print")
    await s.passes(ROUND)
    assert (s.tries(), await headlines(s)) == (2, ["зразок не надіслано"])
    assert "не підходить" in (await words(s))[0]
    photos = [photo.id for photo in await s.farm.all(DrukArmyPhoto)]
    await s.db.commit()
    data = DrukArmySampleIn(photos=photos, minutes=100, comment="Новий")
    await drukarmy_samples.change(s.db, s.sample, data)
    await s.hurries()
    assert (len(s.names()), await s.verdicts(), s.there.one(s.number)["quality_check_comment"]) == (
        2,
        [("there", None)],
        "Новий",
    )
    await s.passes(ROUND)
    assert await headlines(s) == ["зразок не надіслано"]


async def test_tried_again_as_it_is(s):
    s.there.file_answers = [(s.there.error(400, "bad_request"), False)]
    await s.shows(2)
    assert (await s.last()).state == "refused"
    await drukarmy_samples.retry(s.db, s.sample)
    await s.hurries()
    assert (len(s.names()), await s.verdicts(), len(s.there.puts)) == (2, [("there", None)], 1)


async def test_a_file_that_is_gone_here(s):
    await s.presses_sample(2)
    (photo, *_) = await s.farm.all(DrukArmyPhoto)
    await s.db.commit()
    drukarmy_photos.file_of(photo).unlink()
    await s.hurries()
    row = await s.last()
    assert (row.state, row.reason) == ("refused", "A file of this test print cannot be read. Choose its files again.")


async def test_dropped(s):
    with s.offline():
        await s.shows(2)
    await drukarmy_samples.drop(s.db, s.sample)
    assert (await s.samples(), await s.whose()) == ([], [(None, False)] * 2)
    await s.passes(ROUND)
    assert s.tries() == 0


async def test_dropped_with_something_there(s):
    s.there.file_answers = [(None, True), (s.there.error(400, "bad_request"), False)]
    await s.shows(3)
    await drukarmy_samples.drop(s.db, s.sample)
    assert await s.verdicts() == [("there", None)]
    assert await s.whose() == [(s.sample, True), (s.sample, False), (s.sample, False)]
    s.answers("accepted")
    await s.passes(ROUND)
    assert (await s.verdicts(), s.tries()) == ([("there", "accepted")], 2)
    with pytest.raises(HTTPException) as e:
        await drukarmy_samples.drop(s.db, s.sample)
    assert code_of(e.value) == "drukarmy_sample_changed"


async def test_one_that_ended_lets_its_files_go(s):
    with s.offline():
        await s.shows(2)
    await s.becomes("completed")
    await s.passes(1)
    assert await s.verdicts() == [("ended", None)]
    await s.becomes("active")  # again in work, and it does not go by itself
    await s.passes(ROUND)
    assert s.tries() == 0
    await drukarmy_samples.drop(s.db, s.sample)
    assert (await s.samples(), await s.whose()) == ([], [(None, False)] * 2)


@pytest.mark.parametrize("status", ["cancelled", "completed"])
async def test_an_order_closed_and_opened_again(s, status):
    """Between two passes, or after a restore, when there is none: what was pressed before does not go any more."""
    with s.offline():
        await s.shows(2)
    await s.held()
    order = f"/api/v1/projects/{s.project}"
    if status == "completed":
        await s.issues(20, report=False, complete=True)
    else:
        assert (await s.farm.client.patch(order, json={"status": status})).status_code == 200
    assert await s.verdicts() == [("ended", None)]
    assert (await s.farm.client.patch(order, json={"status": "active"})).status_code == 200
    await s.released()
    await s.passes(ROUND)
    assert (s.tries(), await s.verdicts()) == (0, [("ended", None)])


@pytest.mark.parametrize("step", [f"PUT {TAKES}", SENT])
async def test_an_order_closed_while_it_goes(s, step):
    """What was going then fails, and that does not bring it back."""
    order = f"/api/v1/projects/{s.project}"
    step = step if step == SENT else f"{step}/{s.number}"

    async def closes():
        del s.there.before[step]
        assert (await s.farm.client.patch(order, json={"status": "cancelled"})).status_code == 200
        raise httpx.ConnectError("offline")

    s.there.before[step] = closes
    await s.shows(2)
    assert await s.verdicts() == [("ended", None)]
    assert (await s.farm.client.patch(order, json={"status": "active"})).status_code == 200
    await s.passes(ROUND)
    assert (s.names(), await s.verdicts()) == ([], [("ended", None)])


async def test_only_the_closed_orders_sample_ends(s):
    """Another order's goes on."""
    with s.offline():
        await s.shows(2)
    other = Project(name="інше", status="active")
    s.db.add(other)
    await s.db.commit()
    resp = await s.farm.client.patch(f"/api/v1/projects/{other.id}", json={"status": "cancelled"})
    assert (resp.status_code, await s.verdicts()) == (200, [("waiting", None)])


async def test_dropped_in_the_middle_of_a_file(s):
    inside = asyncio.Event()

    async def slow():
        inside.set()
        await asyncio.sleep(60)

    s.there.before[SENT] = slow
    await s.presses_sample(3)
    await drukarmy_sync.hurry_sample(s.db, s.sample)
    await asyncio.wait_for(inside.wait(), 10)
    await asyncio.wait_for(drukarmy_samples.drop(s.db, s.sample), 2)
    del s.there.before[SENT]
    await s.runs()
    await s.passes(ROUND)
    assert (await s.samples(), await s.whose(), s.names()) == ([], [(None, False)] * 3, [])


async def cut_off_once_there(s) -> list[int]:
    """Two photos, given up when PrintArmy has the whole of the first and only its answer is missing."""
    inside, photos = asyncio.Event(), await s.photos(2)

    async def kept_and_silent():
        del s.there.before[SENT]
        s.there.hand_in(s.number, (await s.db.get(DrukArmyPhoto, photos[0])).stored_name)
        await s.db.commit()
        inside.set()
        await asyncio.sleep(60)

    s.there.before[SENT] = kept_and_silent
    await s.presses_sample(photos)
    await drukarmy_sync.hurry_sample(s.db, s.sample)
    await asyncio.wait_for(inside.wait(), 10)
    await asyncio.wait_for(drukarmy_samples.drop(s.db, s.sample), 2)
    await s.runs()
    await s.passes(ROUND)
    assert (await s.samples(), await s.whose(), len(s.names())) == ([], [(None, False)] * 2, 1)
    return photos


async def test_what_lay_there_before_is_no_part_of_the_answer(s):
    """A file of a sample that was given up got there all the same, and the curator returned it. A new sample that
    has it too goes, and the old refusal is not its answer."""
    photos = await cut_off_once_there(s)
    s.answers("rejected", words="Підсушіть пластик")
    await s.passes(ROUND)
    tries = s.tries()
    await s.shows([*photos, *await s.photos(1)])
    await s.passes(ROUND)
    assert (s.tries() - tries, len(s.names()), await s.verdicts()) == (2, 3, [("there", None)])
    assert (s.there.one(s.number)["state"], {there for _, there in await s.whose()}) == ("application", {True})
    s.answers("accepted")
    await s.passes(ROUND)
    assert await s.verdicts() == [("there", "accepted")]


async def test_given_up_with_only_such_a_file_there(s):
    photos = await cut_off_once_there(s)
    s.there.file_answers = [(s.there.error(400, "bad_request"), False)]
    await s.shows([*photos, *await s.photos(1)])
    assert [row.state for row in await s.samples()] == ["refused"]
    await drukarmy_samples.drop(s.db, s.sample)
    assert (await s.samples(), await s.whose()) == ([], [(None, False)] * 3)


async def test_changed_in_the_middle_of_a_file(s):
    """It is cut off as well: nobody waits for minutes to take a wrong video out."""
    inside = asyncio.Event()

    async def slow():
        inside.set()
        await asyncio.sleep(60)

    s.there.before[SENT] = slow
    photos, video = await s.photos(2), await s.video()
    await s.presses_sample([*photos, video])
    await drukarmy_sync.hurry_sample(s.db, s.sample)
    await asyncio.wait_for(inside.wait(), 10)
    said = DrukArmySampleIn(photos=photos, minutes=80, comment="Без відео")
    await asyncio.wait_for(drukarmy_samples.change(s.db, s.sample, said), 2)
    del s.there.before[SENT]
    assert await s.whose() == [(s.sample, False), (s.sample, False), (None, False)]
    await s.hurries()  # at once: what nobody answered about is not of it any more
    assert ([name[-4:] for name in s.names()], await s.verdicts()) == ([".jpg", ".jpg"], [("there", None)])
    await s.passes(ROUND)
    assert len(s.names()) == 2


async def test_changed_with_the_file_nobody_answered_about(s):
    """That one may still get there, whatever else came and went beside it meanwhile."""
    photos = await s.photos(2)
    s.there.file_answers = [(LOST, False)]
    await s.shows(photos)
    for files in ([*photos, await s.video()], photos):
        await drukarmy_samples.change(s.db, s.sample, DrukArmySampleIn(photos=files, minutes=80, comment="Інакше"))
        await s.hurries()
    assert (s.tries(), await s.verdicts()) == (1, [("waiting", None)])
    s.there.hand_in(s.number, (await s.db.get(DrukArmyPhoto, photos[0])).stored_name)
    await s.db.commit()
    await s.passes(6)
    assert (s.tries(), len(set(s.names())), await s.verdicts()) == (2, 2, [("there", None)])


# --- its video ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("held", [False, True])
async def test_the_video_lets_it_go(s, held):
    video = await s.video("processing")
    if held:
        await s.held()
    await s.shows([*await s.photos(2), video])
    await s.passes(90)
    assert (s.tries(), s.there.puts, await headlines(s)) == (0, [], [])
    values = {"video": "ready"}
    photo = await s.db.get(DrukArmyPhoto, video)
    (drukarmy_photos.photos_root() / photo.stored_name).write_bytes(b"MP4")
    await s.db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id == video).values(**values))
    await s.db.commit()
    assert await drukarmy_samples.video_settled(s.db, video) == (s.number, s.sample)
    await s.db.commit()
    assert (await s.last()).since == drukarmy_takes._now()
    await s.hurries()
    assert (len(s.names()), s.names()[0].endswith(".mp4"), await s.verdicts()) == (3, True, [("there", None)])


async def test_a_video_that_was_not_made(s):
    video = await s.video("processing")
    await s.shows([*(photos := await s.photos(2)), video])
    values = {"video": "failed", "failure": "There is no room on the disk."}
    await s.db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id == video).values(**values))
    await s.db.commit()
    assert await drukarmy_samples.video_settled(s.db, video) is None
    await s.db.commit()
    row = await s.last()
    assert (row.state, row.reason) == ("refused", "There is no room on the disk.")
    await s.passes(ROUND)
    assert (s.tries(), await headlines(s)) == (0, ["зразок не надіслано"])
    with pytest.raises(HTTPException, match="422"):
        await drukarmy_samples.change(s.db, s.sample, DrukArmySampleIn(photos=[*photos, video]))
    await s.db.rollback()
    await drukarmy_samples.change(s.db, s.sample, DrukArmySampleIn(photos=photos))
    await s.hurries()
    assert (len(s.names()), await s.verdicts()) == (2, [("there", None)])


async def test_a_video_of_no_sample(s):
    assert await drukarmy_samples.video_settled(s.db, await s.video()) is None


# --- what may be pressed -----------------------------------------------------------------------------------


async def test_two_presses_make_one(s):
    with s.offline():
        first = await s.shows(2)
        with pytest.raises(HTTPException) as e:
            await s.presses_sample(2)
    assert (code_of(e.value), [row.id for row in await s.samples()]) == ("drukarmy_sample_on_its_way", [first])


async def test_how_many_files(s):
    async def refuses(photos: list[int], status: int) -> None:
        with pytest.raises(HTTPException, match=str(status)):
            await s.presses_sample(photos)

    photos, videos = await s.photos(11), [await s.video(), await s.video()]
    await refuses(photos[:1], 422)
    await refuses([photos[0], videos[0]], 422)  # a video stands for no photo
    await refuses(photos, 422)
    await refuses([*photos[:2], *videos], 422)
    await refuses([photos[0], 10**6], 404)
    assert await s.samples() == []
    await s.shows([*photos[:10], videos[0]])
    assert len(s.names()) == 11
    await refuses([], 422)
    await s.shows([videos[1]])  # one more view of the same kit
    assert len(s.names()) == 12


async def test_a_curators_take(s):
    await s.of(state="accepted")
    await s.passes(1)
    photos = await s.photos(2)
    s.reads()
    with pytest.raises(HTTPException) as e:
        await s.presses_sample(photos)
    assert (code_of(e.value), s.reads()) == ("drukarmy_sample_not_needed", [])
    await s.becomes("cancelled")
    await s.of(state="application")
    await s.becomes("cancelled")
    with pytest.raises(HTTPException) as e:
        await s.presses_sample(2)
    assert code_of(e.value) == "drukarmy_sample_not_needed"


async def test_a_colleague_sends_it_in_the_takers_name(s):
    _, number = await _make_user(s.farm.client, username="colleague", permissions=SHIPS)
    colleague = await s.db.get(User, number)
    await s.shows(2, actor=colleague)
    row = await s.last()
    assert (len(s.names()), row.state, row.created_by_id) == (2, "there", number)


# --- by itself ----------------------------------------------------------------------------------------------


async def test_held_after_a_restore(s):
    with s.offline():
        await s.shows(2)
    await s.held()
    await s.sets(25)
    await s.passes(2 * ROUND)
    assert (s.tries(), s.there.puts, await headlines(s)) == (0, [], [])
    s.there.file_answers = [(LOST, False)]
    await drukarmy_samples.retry(s.db, s.sample)
    await s.hurries()
    assert s.tries() == 1
    await s.passes(ROUND)
    assert s.tries() == 1  # cut off on its way, and nobody pressed again
    await drukarmy_samples.retry(s.db, s.sample)
    await s.hurries()
    said = {"time_to_print": 95, "quality_check_comment": COMMENT}
    assert (len(s.names()), await s.verdicts(), s.there.puts) == (2, [("there", None)], [said])


async def test_the_order_is_deleted(s):
    """In the middle of a file: it is cut off, and nothing of it is left here."""
    inside = asyncio.Event()

    async def slow():
        inside.set()
        await asyncio.sleep(60)

    s.there.before[SENT] = slow
    await s.presses_sample(2)
    await drukarmy_sync.hurry_sample(s.db, s.sample)
    await asyncio.wait_for(inside.wait(), 10)
    gone = await asyncio.wait_for(s.farm.client.delete(f"/api/v1/projects/{s.project}"), 20)
    assert gone.status_code == 200, gone.text
    await s.runs()
    await drukarmy_photos.drain()
    assert (await s.samples(), await s.whose(), left()) == ([], [], [])
    await s.passes(ROUND)
    assert (s.tries(), s.names()) == (0, [])


async def test_others_do_not_wait_for_a_file(s):
    inside, go = asyncio.Event(), asyncio.Event()

    async def slow():
        inside.set()
        await go.wait()

    first = s.project, s.number
    await s.of()
    await s.sets(25)
    s.project, s.number = first
    s.there.before[SENT] = slow
    await s.presses_sample(2)
    await drukarmy_sync.hurry_sample(s.db, s.sample)
    await asyncio.wait_for(inside.wait(), 10)
    for _ in range(ROUND + 6):
        s.there.clock.forward(60)
        await asyncio.wait_for(s.runtime.tick(), 20)
    assert {"reserved": 25} in s.there.puts
    await asyncio.wait_for(s.opens(), 5)  # its page is told what is kept
    assert (await s.verdicts(), len(s.names())) == ([("waiting", None)], 0)
    go.set()
    await s.runs()
    assert (await s.verdicts(), len(s.names())) == ([("there", None)], 2)


async def test_a_restore_cuts_the_file_off(s):
    inside = asyncio.Event()

    async def slow():
        inside.set()
        await asyncio.sleep(60)

    s.there.before[SENT] = slow
    await s.presses_sample(2)
    await drukarmy_sync.hurry_sample(s.db, s.sample)
    await asyncio.wait_for(inside.wait(), 10)
    assert await asyncio.wait_for(s.runtime.quiesce_for_restore(5), 10) is True
    del s.there.before[SENT]
    await s.restarts()
    await s.passes(6)
    assert (len(s.names()), await s.verdicts()) == (2, [("there", None)])


@pytest.mark.parametrize("why", ["disconnected", "another account", "no right"])
async def test_who_took_it_is_gone(s, why):
    values = {
        "disconnected": {"drukarmy_refresh_token": None, "drukarmy_token": None},
        "another account": {"drukarmy_code": "zz99"},
    }.get(why)
    if values:
        await s.db.execute(update(User).where(User.id == s.user.id).values(**values))
    else:
        s.user.role = "user"
        s.user.groups = [Group(name="Shippers", permissions=SHIPS)]
    await s.db.commit()
    s.reads()
    await s.shows(2)
    await s.passes(65)
    assert (s.reads(), s.tries(), await s.verdicts()) == ([], 0, [("waiting", None)])
    (notice,) = await words(s)
    assert "підключити" in notice
    await drukarmy_samples.drop(s.db, s.sample)
    assert await s.whose() == [(None, False)] * 2


async def test_no_secret_in_the_log(s, caplog):
    s.there.file_answers = [(LOST, False), (httpx.ConnectError("SECRET"), False)]
    await s.shows(2, comment="SECRET")
    await s.passes(12)
    assert (await s.verdicts(), "SECRET" in caplog.text) == ([("there", None)], False)


async def test_an_ordinary_order_has_no_curator(s):
    customer = (await s.farm.client.post("/api/v1/customers", json={"name": "Сусід"})).json()["id"]
    order = (await s.farm.client.post("/api/v1/projects", json={"name": "П", "customer_id": customer})).json()
    s.project = order["id"]
    with pytest.raises(HTTPException, match="404"):
        await s.presses_sample([1, 2])
    assert await s.db.scalar(select(DrukArmySample.id)) is None
