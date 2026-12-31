"""PrintArmy changed the files of a request after it was taken (spec drukarmy-files, §3).

Once a day the list is compared with what the order is made of: its person is told once of a state of it, the order's
block says it to everybody, and a file PrintArmy took off stays here with a mark. Nothing is changed by itself. The
same tests run on PostgreSQL (``test_drukarmy_list_changes_postgres.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select, update

import backend.app
from backend.app.models.drukarmy import DrukArmyProductFile
from backend.app.models.library import LibraryFile, LibraryFileTag, LibraryTag
from backend.app.models.notification_template import NotificationTemplate
from backend.app.models.product import ProductPart
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.models.user_notification import UserNotification
from backend.app.services import drukarmy_news, drukarmy_sync, drukarmy_takes, drukarmy_unpack
from backend.app.services.drukarmy_restore import HELD
from backend.app.services.notification_service import notification_service
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_catalog import BIG, SMALL
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_file_versions import (  # noqa: F401
    CASE,
    LID,
    NEW,
    SPECS,
    Shelf,
    runtime,
    shelf as _shelf,
    stl,
)
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import REQUEST, card
from backend.tests.unit.test_plate_objects import project

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

HOOK, SET = "гак.stl", "набір.3mf"
GONE = {"discarded_at": "2026-12-19T10:00:00Z"}
MARK = "drukarmy_withdrawn"
NONE = {"added": 0, "removed": 0, "count": 0, "params": 0, "contents": 0}
_TELL = drukarmy_news.tell


class Lists(Shelf):
    """The maker's farm, and what a request's list has now."""

    news: list[tuple[str, dict]]
    folder: Path

    def body(self, qty: int = 2, **changes) -> dict:
        return self.keeps(CASE, qty=qty, **changes)

    def lid(self, **changes) -> dict:
        return self.keeps(LID, at=1, **changes)

    def hook(self, **changes) -> dict:
        return self.keeps(HOOK, at=2, **changes)

    def lists(self, *files: dict, request: int = REQUEST, variant=None) -> None:
        self.shows(card(request, variant=variant), *files)

    def ready(self, *plates, **changes) -> dict:
        path = project(self.folder / "made.3mf", [list(plate) for plate in plates])
        return self.keeps(SET, path.read_bytes(), at=3, **changes)

    async def of(self, *files: dict, request: int = REQUEST, variant=None) -> dict:
        self.lists(*files, request=request, variant=variant)
        out = await self.take(20, request)
        await self.come(out)
        return out

    async def says(self, out: dict) -> dict | None:
        """What the block says of the list: how many of each kind, without those there are none of."""
        said = (await self.block(out))["changes"]
        return said and {kind: said[kind] for kind in NONE if said[kind]}

    def heard(self) -> list[dict]:
        """What its person was told of the list since the last look."""
        told = [facts for what, facts in self.news if what == "list"]
        self.news.clear()
        return told

    async def becomes(self, out: dict, status: str) -> None:
        await self.db.execute(update(Project).where(Project.id == out["project_id"]).values(status=status))
        await self.db.commit()

    async def tagged(self) -> set[str]:
        """The library's files that have the mark: in the badge and in the filter alike."""
        rows = await self.db.execute(
            select(LibraryFile.filename)
            .join(LibraryFileTag, LibraryFileTag.file_id == LibraryFile.id)
            .join(LibraryTag, LibraryTag.id == LibraryFileTag.tag_id)
            .where(LibraryTag.code == MARK)
        )
        found = set(rows.scalars())
        assert found == {row.filename for row in await self.all(LibraryFile) if MARK in (row.file_tags or [])}
        await self.db.commit()
        return found


@pytest.fixture
async def lists(_shelf, monkeypatch, tmp_path):  # noqa: F811
    _shelf.__class__ = Lists
    _shelf.news, _shelf.folder = [], tmp_path
    if await _shelf.db.scalar(select(LibraryTag.id).where(LibraryTag.code == MARK)) is None:  # m341's
        _shelf.db.add(LibraryTag(name="Not current", name_key=MARK, is_system=True, code=MARK))
        await _shelf.db.commit()

    async def tell(take_id, what, **facts):
        _shelf.news.append((what, facts))

    monkeypatch.setattr(drukarmy_news, "tell", tell)
    monkeypatch.setattr(drukarmy_unpack, "runtime", drukarmy_unpack.UnpackRuntime())
    yield _shelf
    await drukarmy_unpack.runtime.stop()


# --- what is told ---------------------------------------------------------------------------


async def test_the_block_says_how_the_list_differs(lists):
    out = await lists.of(lists.body(), lists.lid())
    await lists.day()
    assert await lists.says(out) is None and lists.heard() == []
    lists.lists(lists.body(qty=3, layer_height=0.1), lists.hook())
    await lists.day()
    now = {"added": 1, "removed": 1, "count": 1, "params": 1}
    assert await lists.says(out) == now and lists.heard() == [now]
    said = (await lists.block(out))["changes"]
    # Of the case both the count and the layer are others: that is one file.
    assert said == {**NONE, **now, "files": 3, "settled": False, "can_open": True}


async def test_nothing_is_changed_by_itself(lists):
    out = await lists.of(lists.body(), lists.lid())
    (line,) = await lists.all(ProjectLine)
    before = [(part.name, part.qty_per_unit, part.print_params) for part in await lists.all(ProductPart)]
    files = await lists.files()
    lists.lists(lists.body(qty=3, layer_height=0.1), lists.hook())
    await lists.day()
    assert [(part.name, part.qty_per_unit, part.print_params) for part in await lists.all(ProductPart)] == before
    assert await lists.files() == files
    assert {entry["name"]: entry["qty"] for entry in (await lists.block(out))["files"]} == {CASE: 2, LID: 1}


async def test_one_notice_for_one_state(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(), lists.lid(), lists.hook())
    for told in ([{"added": 1}], [], []):
        await lists.day()
        assert lists.heard() == told
    lists.lists(lists.body(qty=3), lists.lid(), lists.hook())  # one change more
    await lists.day()
    assert lists.heard() == [{"added": 1, "count": 1}]
    lists.lists(lists.body(), lists.lid(), lists.hook())  # and back to what was told already
    await lists.day()
    assert lists.heard() == [] and await lists.says(out) == {"added": 1}
    lists.lists(lists.body(), lists.lid())
    await lists.day()
    assert await lists.says(out) is None
    lists.lists(lists.body(), lists.lid(), lists.hook())
    await lists.day()
    assert lists.heard() == [] and await lists.says(out) == {"added": 1}


async def test_a_press_looks_without_waiting_and_is_no_news(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(), lists.lid(), lists.hook())
    assert (await lists.again(out))["changes"]["added"] == 1
    await lists.day()
    assert lists.heard() == []


async def test_a_list_that_is_not_shown_leaves_what_is_known(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(), lists.lid(), lists.hook())
    await lists.day()
    lists.heard()
    lists.fake.answers[SPECS] = lists.fake.error(404, "not_found")
    lists.fake.access["ACCESS"] = lists.fake.clock.now
    await lists.day()
    assert await lists.says(out) == {"added": 1} and lists.heard() == []
    del lists.fake.answers[SPECS]
    lists.lists()
    await lists.day()
    assert await lists.says(out) == {"added": 1} and lists.heard() == [] and await lists.tagged() == set()


async def test_a_finished_take_or_a_closed_order_is_not_compared(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(), lists.lid(), lists.hook())
    await lists.day()
    assert await lists.says(out) == {"added": 1}
    lists.lists(lists.body(qty=5), lists.hook())
    lists.heard()
    await lists.becomes(out, "completed")
    asked = lists.reads()
    await lists.day()
    assert lists.heard() == [] and lists.reads() == asked and (await lists.block(out))["changes"] is None
    await lists.becomes(out, "active")
    lists.there(out["take_id"], state="cancelled")
    await lists.day()
    assert lists.heard() == [] and lists.reads() == asked and (await lists.block(out))["changes"] is None


async def test_nothing_is_compared_by_itself_after_a_restore(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.db.add(Settings(key=HELD, value="true"))
    await lists.db.commit()
    lists.lists(lists.body(), lists.lid(), lists.hook())
    await lists.day()
    assert await lists.says(out) is None and lists.heard() == []
    await drukarmy_sync.resume(lists.db)
    await lists.day()
    assert await lists.says(out) == {"added": 1} and lists.heard() == [{"added": 1}]


async def test_another_reader_sees_the_line_without_the_button(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(), lists.lid(), lists.hook())
    await lists.day()
    await lists.joins("colleague")
    said = (await lists.block(out))["changes"]
    assert (said["added"], said["can_open"]) == (1, False)


async def test_the_notice_names_the_request_and_the_numbers_only(lists, monkeypatch):
    shipped = Path(backend.app.__file__).parent / "data" / "notification_templates_uk.json"
    row = json.loads(shipped.read_text(encoding="utf-8"))["drukarmy_take"]
    lists.db.add(NotificationTemplate(event_type="drukarmy_take", is_default=True, **row))
    await lists.db.commit()
    notification_service.clear_template_cache()
    monkeypatch.setattr(drukarmy_news, "tell", _TELL)
    await lists.of(lists.body(), lists.lid(), lists.ready(["вісь"]))
    lists.lists(lists.body(qty=3, layer_height=0.1), lists.hook(), lists.ready(["вісь"]))
    await lists.day()
    notification_service.clear_template_cache()
    (said,) = await lists.all(UserNotification)
    assert said.title == "ДрукАрмія: файли запиту змінилися" and str(REQUEST) in said.message
    what = "Додано 1, прибрано 1, інша кількість у 1, інші параметри друку в 1. Подробиці – на сторінці замовлення."
    assert said.message.split("\n", 1)[1] == what
    assert not any(word in said.message for word in ("http", ".stl", "SECRET", "гак"))


async def test_a_new_version_of_a_3mf_says_what_is_new_in_it(lists):
    out = await lists.of(lists.ready(["вісь", "вісь", "ручка"]))
    await drukarmy_unpack.runtime.pass_once()
    newer = lists.ready(["вісь", "ручка"], stl_file_updated_at=NEW)
    lists.lists(newer)
    await lists.day()
    assert await lists.says(out) is None  # what is in it is not known before it is here
    lists.heard()
    await lists.renewed(out)
    assert await lists.says(out) == {"contents": 1} and lists.heard() == []  # whoever loaded it looks at the order now
    await lists.day(0.03)  # the next round, not the next day
    assert await lists.says(out) == {"contents": 1} and lists.heard() == [{"contents": 1}]
    lists.lists(lists.ready(["вісь", "вісь", "ручка"], stl_file_updated_at="2026-12-26T10:00:00Z"))
    await lists.renewed(out)
    assert await lists.says(out) is None  # the same as the order's again


async def test_a_new_version_says_it_beside_the_rest_and_in_every_order_of_it(lists):
    first = await lists.of(lists.ready(["вісь", "вісь", "ручка"]), lists.hook())
    await drukarmy_unpack.runtime.pass_once()
    other = await lists.of(lists.ready(["вісь", "вісь", "ручка"]), request=REQUEST + 1)
    newer = lists.ready(["вісь", "ручка"], stl_file_updated_at=NEW)
    lists.lists(newer)
    await lists.day()
    assert await lists.says(first) == {"removed": 1} and lists.heard() == [{"removed": 1}]
    await lists.renewed(first)
    assert await lists.says(first) == {"removed": 1, "contents": 1}
    assert await lists.says(other) == {"contents": 1}
    await lists.day(0.03)
    assert await lists.says(first) == {"removed": 1, "contents": 1}


async def test_a_new_version_says_nothing_of_a_3mf_that_left_the_list(lists):
    out = await lists.of(lists.ready(["вісь", "вісь", "ручка"]), lists.hook())
    await drukarmy_unpack.runtime.pass_once()
    lists.lists(lists.ready(["вісь", "ручка"], stl_file_updated_at=NEW), lists.hook())
    await lists.renewed(out)
    lists.lists(lists.hook())
    await lists.day()
    assert await lists.says(out) == {"removed": 1}
    (gone,) = await lists.all(DrukArmyProductFile, DrukArmyProductFile.da_name == SET)
    await drukarmy_takes.look_again(lists.db, gone.id)  # a version that was on its way comes only now
    assert await lists.says(out) == {"removed": 1}


async def test_an_order_whose_line_is_gone_has_nothing_to_change(lists):
    out = await lists.of(lists.body(), lists.lid())
    (line,) = await lists.all(ProjectLine)
    answer = await lists.client.delete(f"/api/v1/projects/{out['project_id']}/lines/{line.id}")
    assert answer.status_code in (200, 204), answer.text
    lists.lists(lists.body(), lists.lid(), lists.hook())
    await lists.day()
    assert await lists.says(out) is None and lists.heard() == []


# --- a file PrintArmy took off ---------------------------------------------------------------


async def test_a_discarded_file_is_marked_and_kept(lists):
    out = await lists.of(lists.body(), lists.lid())
    parts = {part.name for part in await lists.all(ProductPart)}
    lists.lists(lists.body(), lists.lid(**GONE))
    await lists.day()
    assert await lists.tagged() == {LID} and await lists.says(out) == {"removed": 1}
    assert {name for name, _ in await lists.files()} == {CASE, LID}
    assert {part.name for part in await lists.all(ProductPart)} == parts
    tags = lists.said(await lists.client.get("/api/v1/library/tags"))
    assert next(tag for tag in tags if tag["code"] == MARK)["file_count"] == 1
    (entry,) = [entry for entry in (await lists.block(out))["files"] if entry["name"] == LID]
    assert (entry["state"], entry["error"]) == ("ready", "unlisted") and entry["library_file_id"] is not None


async def test_a_file_that_left_the_only_list_is_marked(lists):
    await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body())
    await lists.day()
    assert await lists.tagged() == {LID}


async def test_the_mark_goes_when_it_is_back(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(), lists.lid(**GONE))
    await lists.day()
    lists.lists(lists.body(), lists.lid())
    await lists.day()
    assert await lists.tagged() == set() and await lists.says(out) is None


async def test_a_press_marks_too(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(), lists.lid(**GONE))
    await lists.again(out)
    assert await lists.tagged() == {LID}


async def test_the_next_order_marks_what_its_list_has_no_more(lists):
    """Its own list says it, whether anybody compares the first order's or not."""
    first = await lists.of(lists.body(), lists.lid())
    await lists.becomes(first, "completed")
    await lists.of(lists.body(), lists.lid(**GONE), request=7)
    assert await lists.tagged() == {LID}
    await lists.of(lists.body(), lists.lid(), request=8)
    assert await lists.tagged() == set()


async def test_gone_from_one_variant_of_two_is_no_mark(lists):
    out = await lists.of(lists.body(), lists.lid(), variant=SMALL)
    await lists.of(lists.body(), lists.lid(), request=7, variant=BIG)
    lists.lists(lists.body(), variant=SMALL)
    await lists.day()
    assert await lists.says(out) == {"removed": 1} and await lists.tagged() == set()


async def test_gone_from_another_requests_own_list_is_no_mark(lists):
    mine, other = await lists.of(lists.body(), lists.lid()), await lists.of(lists.body(), lists.lid(), request=7)
    lists.lists(lists.body())
    await lists.day()
    assert await lists.says(mine) == {"removed": 1} and await lists.says(other) is None
    assert await lists.tagged() == set()
    lists.lists(lists.body(), request=7)  # now nobody's list has it
    await lists.day()
    assert await lists.tagged() == {LID}


async def test_a_file_the_person_replaced_is_not_marked(lists):
    out = await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(**GONE), lists.lid())
    await lists.day()
    assert await lists.tagged() == {CASE}
    await lists.by_hand(stl("мій корпус"))
    assert await lists.tagged() == set()
    await lists.day()
    assert await lists.tagged() == set() and await lists.says(out) == {"removed": 1}


async def test_a_new_version_and_a_scan_keep_the_mark(lists, tmp_path):
    await lists.lies_on_a_share(tmp_path)
    await lists.of(lists.body(), lists.lid())
    lists.lists(lists.body(**GONE), lists.lid())
    await lists.day()
    path = lists.share / "W02453 Корпус" / CASE
    await lists.on_the_share(path.read_bytes())  # nothing is another there
    assert await lists.tagged() == {CASE}
    await lists.on_the_share(stl("мій корпус"))
    assert await lists.tagged() == set()
