"""A file PrintArmy has changed since it was loaded (spec drukarmy-progress, §6).

Once a day BamDude compares the files of a take with PrintArmy's list. A newer one is told of once and
marked in the order until its person loads it; then it is the next version of the same library file. The
same tests run on PostgreSQL (``test_drukarmy_file_versions_postgres.py``).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select, update

from backend.app.api.routes.library import to_absolute_path
from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyTake
from backend.app.models.group import Group
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.library_scan import LibraryScanJob
from backend.app.models.product import ProductPart
from backend.app.services import drukarmy_connection, drukarmy_files, drukarmy_news, drukarmy_sync, drukarmy_takes
from backend.app.services.drukarmy_files import file_runtime
from backend.app.services.library_scan import run_scan
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import _connect, clock  # noqa: F401
from backend.tests.integration.test_drukarmy_files import Depot, place, runtime, states, stl  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import started
from backend.tests.integration.test_drukarmy_takes import API, REQUEST, RIGHTS, card, refused
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

CASE, LID = "корпус.stl", "кришка.stl"
NEW, LATER = "2026-12-20T10:00:00Z", "2026-12-21T10:00:00Z"
FILES = "/api/v1/library/files"
SPECS = f"/api/requests/{REQUEST}/print_specs"
PLAIN, NEWER = (False, None), (True, None)


class Shelf(Depot):
    """The maker's farm a day later, and another."""

    sync: drukarmy_sync.SyncRuntime
    told: list[tuple[int, str]]
    share: Path
    root: int
    people: dict[str, str]
    #: Nothing is loaded while a request is being answered: the tests' SQLite is one connection for everybody.
    answered: asyncio.Event

    def renews(self, when: str = NEW, content: bytes | httpx.Response | None = None, name: str = CASE) -> None:
        """PrintArmy puts another file in the place of the case."""
        case = self.keeps(name, content or stl(f"корпус {when}"), qty=2, stl_file_updated_at=when)
        self.shows(card(), case, self.keeps(LID, at=1))

    async def taken(self, quantity: int = 20) -> dict:
        out = await self.take(quantity)
        assert set(states(await self.come(out)).values()) == {("ready", None)}
        return out

    async def day(self, days: float = 1) -> None:
        self.fake.clock.forward(days * 24 * 3600)
        await self.sync.tick()

    def reads(self) -> int:
        """How many times PrintArmy was asked for the list of files."""
        return [path for path, _ in self.fake.asked].count(SPECS)

    async def marks(self, out: dict) -> dict[str, tuple[bool, str | None]]:
        """Each file of the order: whether PrintArmy has another version, and why it was not loaded."""
        return {entry["name"]: (entry["newer"], entry["error"]) for entry in (await self.block(out))["files"]}

    async def take(self, *args, **wish) -> dict:
        self.answered.clear()
        out = await super().take(*args, **wish)
        self.answered.set()
        return out

    async def again(self, out: dict) -> dict:
        return await self.renewed(out, newer=False)

    async def presses(self, out: dict, newer: bool = True) -> httpx.Response:
        self.answered.clear()
        resp = await self.client.post(f"{API}/orders/{out['project_id']}/files", params={"newer": newer})
        self.answered.set()
        return resp

    async def renewed(self, out: dict, newer: bool = True) -> dict:
        self.said(await self.presses(out, newer))
        return await self.come(out)

    async def case(self) -> SimpleNamespace:
        """The library's file of the case, as it is now."""
        (row, *_) = await self.all(LibraryFile, LibraryFile.filename == CASE)
        now = {column.key: getattr(row, column.key) for column in LibraryFile.__table__.columns}
        await self.db.commit()
        return SimpleNamespace(**now)

    async def content(self) -> bytes:
        return to_absolute_path((await self.case()).file_path).read_bytes()

    async def previous(self) -> list[LibraryFileVersion]:
        found = await self.all(LibraryFileVersion)
        await self.db.commit()
        return found

    # --- other people ---
    def acts(self, name: str) -> None:
        """Who the requests come from, from here on."""
        self.client.headers["Authorization"] = self.people[name]

    async def joins(self, name: str, *rights: str) -> None:
        """Somebody else, whose files go to the same folder; they act from here on."""
        rights = [*RIGHTS, "orders:read", "library:read_all", *rights]
        auth, _ = await _make_user(self.client, username=name, permissions=rights)
        self.people[name] = auth["Authorization"]
        self.acts(name)
        await _connect(self.client, self.fake, self.fake.clock)
        await self.shares_the_folder()

    async def shares_the_folder(self) -> None:
        folder = {"kind": "picked", "folder_id": self.root} if self.root else {"kind": "shared"}
        resp = await self.client.put(f"{API}/settings", json=folder)
        assert resp.status_code == 200, resp.text

    async def both(self, *rights: str) -> tuple[dict, dict]:
        """My order and a colleague's of one product, with one library file between them; I act."""
        await self.shares_the_folder()
        mine = await self.taken()
        await self.joins("colleague", *rights)
        theirs = await self.taken(4)
        self.acts("me")
        assert len(await self.all(LibraryFile)) == 2
        return mine, theirs

    # --- the file is changed here ---
    async def by_hand(self, content: bytes) -> None:
        """A new version uploaded in the library."""
        case = await self.case()
        files = {"file": (CASE, content, "application/octet-stream")}
        await self._commit(case.id, await self.client.post(f"{FILES}/{case.id}/versions/stage", files=files))

    async def back(self) -> None:
        """The previous version returned."""
        case = await self.case()
        await self._commit(case.id, await self.client.post(f"{FILES}/{case.id}/versions/stage-previous"))

    async def _commit(self, file_id: int, staged: httpx.Response) -> None:
        assert staged.status_code == 200, staged.text
        body = {name: staged.json()[name] for name in ("stage_id", "identity")}
        done = await self.client.post(f"{FILES}/{file_id}/versions", json=body)
        assert done.status_code == 200, done.text

    async def on_the_share(self, content: bytes) -> None:
        """Written over outside BamDude, and found by a scan."""
        path = self.share / "W02453 Корпус" / CASE
        assert path.is_file()
        path.write_bytes(content)
        job = LibraryScanJob(folder_id=self.root, status="queued")
        self.db.add(job)
        await self.db.commit()
        await run_scan(job.id)
        await self.db.refresh(job)
        assert job.status == "finished", job.error
        await self.db.commit()

    async def lies_on_a_share(self, tmp_path) -> None:
        self.share = tmp_path / "nas"
        self.share.mkdir()
        root = LibraryFolder(name="NAS", is_external=True, external_path=str(self.share), shared=True)
        self.db.add(root)
        await self.db.commit()
        self.root = root.id
        await self.shares_the_folder()

    async def becomes_read_only(self) -> None:
        await self.db.execute(update(LibraryFolder).where(LibraryFolder.is_external).values(external_readonly=True))
        await self.db.commit()


@pytest.fixture
async def shelf(committing_client, db_session, takes, clock, monkeypatch):  # noqa: F811
    """Everybody's connection holds: PrintArmy's fake knows one person's tokens at a time."""

    async def token(_db, _user, **_):
        await _db.commit()
        return "ACCESS"

    await _connect(committing_client, takes, clock)
    assert (await committing_client.get(f"{API}/account")).status_code == 200
    monkeypatch.setattr(drukarmy_connection, "usable_token", token)
    takes.live = lambda _request: True
    monkeypatch.setattr(drukarmy_sync, "_monotonic", lambda: clock.mono)
    shelf = Shelf(committing_client, db_session, takes)
    shelf.told, shelf.root, shelf.answered = [], 0, asyncio.Event()
    load = file_runtime._load

    async def after_the_answer(job):
        await shelf.answered.wait()
        await load(job)

    monkeypatch.setattr(file_runtime, "_load", after_the_answer)
    shelf.people = {"me": committing_client.headers["Authorization"]}

    async def tell(take_id, what, **facts):
        if what == "files":
            shelf.told.append((take_id, facts["names"]))

    monkeypatch.setattr(drukarmy_news, "tell", tell)
    shelf.shows(card(), shelf.keeps(CASE, qty=2), shelf.keeps(LID, at=1))
    shelf.sync = started()
    takes.asked.clear()
    yield shelf
    await shelf.sync.stop()


# --- it is told once, and marked ------------------------------------------------------------------


async def test_a_newer_file_is_told_once_and_shown(shelf):
    out = await shelf.taken()
    assert await shelf.marks(out) == {CASE: PLAIN, LID: PLAIN}
    assert not (await shelf.block(out))["can_update"]
    shelf.renews()
    await shelf.day()
    block = await shelf.block(out)
    assert await shelf.marks(out) == {CASE: NEWER, LID: PLAIN}
    assert states(block)[CASE] == ("ready", None) and block["can_update"] and not block["can_retry"]
    await shelf.day()
    assert shelf.told == [(out["take_id"], CASE)]
    shelf.renews(LATER)
    await shelf.day()
    assert shelf.told == [(out["take_id"], CASE)] * 2


async def test_the_list_is_read_once_a_day_and_not_of_a_finished_take(shelf):
    out = await shelf.taken()
    asked = shelf.reads()
    for _ in range(47):
        await shelf.day(1 / 48)
    assert shelf.reads() == asked
    await shelf.day(1 / 24)
    assert shelf.reads() == asked + 1
    shelf.there(out["take_id"], state="fulfilled", shipped=20, printed=20)
    await shelf.day(3)
    assert shelf.reads() == asked + 1


async def test_a_press_is_the_days_reading(shelf):
    out = await shelf.taken()
    await shelf.day(1 / 2)
    await shelf.renewed(out)
    asked = shelf.reads()
    await shelf.day(3 / 4)
    assert shelf.reads() == asked
    await shelf.day(1 / 2)
    assert shelf.reads() == asked + 1


async def test_two_orders_of_one_product_are_one_notification(shelf):
    first, second = await shelf.taken(), await shelf.taken(4)
    shelf.renews()
    await shelf.day()
    assert [names for _, names in shelf.told] == [CASE]
    assert (await shelf.marks(first))[CASE] == (await shelf.marks(second))[CASE] == NEWER


async def test_two_people_are_told_each(shelf):
    mine, theirs = await shelf.both()
    shelf.renews()
    await shelf.day()
    assert sorted(shelf.told) == [(mine["take_id"], CASE), (theirs["take_id"], CASE)]


@pytest.mark.parametrize("copy", ["old", "reused"])
async def test_a_change_before_the_first_daily_reading_is_told(shelf, copy):
    """A copy from before the times were kept has its own as the newest known (m333), a colleague's reused
    one has the time of theirs."""
    mine, theirs = await shelf.both()
    if copy == "old":
        await shelf.db.execute(update(DrukArmyTake).values(files_checked_at=None))
        await shelf.db.commit()
    copies = await shelf.all(DrukArmyFileCopy)
    assert len(copies) == 4 and all(one.newest_at == one.da_updated_at is not None for one in copies)
    await shelf.db.commit()
    shelf.renews()
    await shelf.day()
    assert sorted(shelf.told) == [(mine["take_id"], CASE), (theirs["take_id"], CASE)]


async def test_another_order_of_the_product_shows_it_too(shelf):
    first = await shelf.taken()
    shelf.renews()
    second = await shelf.taken(4)
    assert (await shelf.block(second))["notes"] == []
    assert (await shelf.marks(first))[CASE] == (await shelf.marks(second))[CASE] == NEWER


async def test_drukarmy_shows_the_files_no_more(shelf):
    out = await shelf.taken()
    shelf.renews()
    await shelf.day()
    before = await shelf.block(out)
    shelf.fake.answers[SPECS] = shelf.fake.error(404, "not_found")
    shelf.fake.access["ACCESS"] = shelf.fake.clock.now  # the token itself holds, when it is asked about
    await shelf.day(2)
    (row,) = await shelf.all(DrukArmyTake)
    assert row.files_checked_at == shelf.fake.clock.now.replace(tzinfo=None)  # the list was asked for
    await shelf.db.commit()
    refused(await shelf.presses(out), 409, "drukarmy_files_closed")
    assert (await shelf.block(out))["files"] == before["files"] and len(shelf.told) == 1


# --- it becomes a new version -----------------------------------------------------------------------


async def test_the_new_version_takes_the_old_ones_place(shelf):
    mine, theirs = await shelf.both()
    old = await shelf.case()
    before = (old.id, old.filename, old.folder_id, old.created_by_id, old.created_at)
    parts = [(part.id, part.name) for part in await shelf.all(ProductPart)]
    was = await shelf.content()
    shelf.renews()
    await shelf.day()
    shelf.fake.asked.clear()
    block = await shelf.renewed(mine)
    assert shelf.fetched() == [f"{CASE}-0"]
    assert states(block) == {CASE: ("ready", None), LID: ("ready", None)} and not block["can_update"]
    new = await shelf.case()
    assert (new.id, new.filename, new.folder_id, new.created_by_id, new.created_at) == before
    assert await shelf.content() == stl(f"корпус {NEW}") != was
    assert [(part.id, part.name) for part in await shelf.all(ProductPart)] == parts
    assert len(await shelf.all(LibraryFile)) == 2
    ((version),) = await shelf.previous()
    assert (version.library_file_id, version.file_hash, version.origin) == (old.id, old.file_hash, "upload")
    assert await shelf.marks(mine) == await shelf.marks(theirs) == {CASE: PLAIN, LID: PLAIN}
    await shelf.day()
    assert len(shelf.told) == 2


async def test_while_it_loads_the_old_file_is_there(shelf):
    out = await shelf.taken()
    old = await shelf.case()
    shelf.renews()
    await shelf.day()
    go = asyncio.Event()
    shelf.fake.before[place(CASE)] = go.wait
    shelf.fake.asked.clear()
    block = shelf.said(await shelf.presses(out))
    (case, lid) = block["files"]
    assert (case["state"], case["updating"], case["library_file_id"]) == ("ready", True, old.id)
    assert not lid["updating"] and not block["can_update"]
    shelf.said(await shelf.presses(out))
    go.set()
    block = await shelf.come(out)
    assert not block["files"][0]["updating"] and shelf.fetched() == [f"{CASE}-0"]
    assert len(await shelf.previous()) == 1


async def test_after_a_restart_the_button_is_there_again(shelf):
    out = await shelf.taken()
    shelf.renews()
    await shelf.day()
    shelf.fake.before[place(CASE)] = asyncio.Event().wait
    shelf.said(await shelf.presses(out))
    await file_runtime.stop()
    shelf.fake.before.clear()
    file_runtime.start()
    block = await shelf.block(out)
    assert (await shelf.marks(out))[CASE] == NEWER and block["can_update"] and not block["files"][0]["updating"]
    assert not (await shelf.renewed(out))["can_update"]


async def test_on_a_share_it_is_written_in_place(shelf, tmp_path):
    await shelf.lies_on_a_share(tmp_path)
    out = await shelf.taken()
    path = (await shelf.case()).file_path
    shelf.renews()
    await shelf.day()
    await shelf.renewed(out)
    assert (await shelf.case()).file_path == path
    assert (shelf.share / "W02453 Корпус" / CASE).read_bytes() == stl(f"корпус {NEW}")
    assert (await shelf.marks(out))[CASE] == PLAIN


async def test_retry_replaces_nothing(shelf):
    out = await shelf.taken()
    old = await shelf.case()
    shelf.renews()
    await shelf.again(out)
    assert (await shelf.case()).file_hash == old.file_hash and (await shelf.marks(out))[CASE] == NEWER


# --- somebody changes the file here ------------------------------------------------------------------


@pytest.mark.parametrize("read", [False, True], ids=["on the day", "after a reading"])
@pytest.mark.parametrize("way", ["back", "by_hand", "on_the_share"])
async def test_any_other_version_is_not_theirs(shelf, tmp_path, way, read):
    """The mark is back for everybody whose order uses the file, and nobody is told: PrintArmy changed nothing."""
    if way == "on_the_share":
        await shelf.lies_on_a_share(tmp_path)
    mine, theirs = await shelf.both()
    if way == "back":
        shelf.renews()
        assert not (await shelf.renewed(mine))["can_update"]
    shelf.told.clear()
    if read:
        await shelf.day()
    await (shelf.back() if way == "back" else getattr(shelf, way)(stl("моє")))
    assert (await shelf.marks(mine))[CASE] == (await shelf.marks(theirs))[CASE] == NEWER
    await shelf.day()
    assert (await shelf.marks(mine))[CASE] == (await shelf.marks(theirs))[CASE] == NEWER and shelf.told == []
    await shelf.joins("third")
    shelf.fake.asked.clear()
    block = await shelf.come(await shelf.take(2))
    assert shelf.fetched() == [f"{CASE}-0"]
    # On a share the name is taken, and nothing is written over.
    assert states(block)[CASE] == (("failed", "name_taken") if way == "on_the_share" else ("ready", None))
    assert (block["files"][0]["library_file_id"] or None) != (await shelf.case()).id


async def test_a_file_without_a_time_is_nobodys_copy(shelf):
    """PrintArmy says no time of a file, and the colleague's is not its version any more: an unknown time is
    not the same as another unknown one."""
    await shelf.both()
    await shelf.by_hand(stl("моє"))
    case = shelf.keeps(CASE, qty=2, stl_file_updated_at=None, updated_at=None)
    shelf.shows(card(), case, shelf.keeps(LID, at=1))
    await shelf.joins("third")
    shelf.fake.asked.clear()
    out = await shelf.take(2)
    assert states(await shelf.come(out))[CASE] == ("ready", None) and shelf.fetched() == [f"{CASE}-0"]


@pytest.mark.parametrize("way", ["on_the_share", "by_hand", "attached again", "read-only"])
async def test_the_same_bytes_only_clear_the_mark(shelf, tmp_path, way):
    theirs = stl(f"корпус {NEW}")
    if way in ("on_the_share", "read-only"):
        await shelf.lies_on_a_share(tmp_path)
    out, other = await shelf.both()
    if way == "attached again":
        theirs = stl(CASE)
    shelf.renews(content=theirs)
    await shelf.day()
    if way in ("on_the_share", "read-only"):
        await shelf.on_the_share(theirs)
    elif way == "by_hand":
        await shelf.by_hand(theirs)
    if way == "read-only":
        # Nobody may write where the file lies, and the person's folder is another one now.
        await shelf.becomes_read_only()
        assert (await shelf.client.put(f"{API}/settings", json={"kind": "own"})).status_code == 200
    before, kept = await shelf.case(), len(await shelf.previous())
    assert (await shelf.marks(out))[CASE] == NEWER
    await shelf.renewed(out)
    assert (await shelf.marks(out))[CASE] == PLAIN
    after = await shelf.case()
    assert (after.id, after.file_path, after.file_hash) == (before.id, before.file_path, before.file_hash)
    assert len(await shelf.previous()) == kept
    assert (await shelf.marks(other))[CASE] == PLAIN


async def test_a_version_written_after_the_same_bytes_is_not_called_theirs(shelf, monkeypatch):
    out = await shelf.taken()
    shelf.renews(content=stl(CASE))
    await shelf.day()
    written = drukarmy_files.write_version

    async def and_then_by_hand(db, **version):
        outcome = await written(db, **version)
        await shelf.by_hand(stl("another one"))
        return outcome

    monkeypatch.setattr(drukarmy_files, "write_version", and_then_by_hand)
    await shelf.renewed(out)
    assert (await shelf.marks(out))[CASE] == NEWER


# --- what is not written over -------------------------------------------------------------------------


async def test_a_file_of_another_type_is_not_written_over(shelf):
    out = await shelf.taken()
    old = await shelf.case()
    shelf.renews(name="корпус.3mf")
    await shelf.day()
    assert (await shelf.marks(out))[CASE] == (True, "other_type") and not (await shelf.block(out))["can_update"]
    shelf.fake.asked.clear()
    await shelf.renewed(out)
    assert shelf.fetched() == [] and (await shelf.case()).file_hash == old.file_hash
    assert (await shelf.marks(out))[CASE] == (True, "other_type")
    shelf.renews(LATER)
    await shelf.day()
    assert (await shelf.marks(out))[CASE] == NEWER and (await shelf.block(out))["can_update"]


async def test_a_file_that_never_came_is_not_loaded_as_another_type(shelf):
    """The name in the library and the part are the first file's: bytes of another type are not put under it."""
    shelf.renews(content=httpx.Response(500))
    out = await shelf.take()
    assert states(await shelf.come(out))[CASE] == ("failed", "unreachable")
    shelf.renews(LATER, name="корпус.3mf")
    shelf.fake.asked.clear()
    block = await shelf.again(out)
    assert states(block)[CASE] == ("failed", "other_type") and shelf.fetched() == []
    shelf.renews(LATER)
    assert states(await shelf.again(out))[CASE] == ("ready", None)


async def test_a_file_that_left_the_list_says_so(shelf):
    out = await shelf.taken()
    shelf.shows(card(), shelf.keeps(LID, at=1))
    await shelf.day()
    assert await shelf.marks(out) == {CASE: (False, "unlisted"), LID: PLAIN}
    assert states(await shelf.block(out))[CASE] == ("ready", "unlisted")
    assert not (await shelf.block(out))["can_update"] and shelf.told == []
    shelf.shows(card(), shelf.keeps(CASE, qty=2), shelf.keeps(LID, at=1))
    await shelf.day()
    assert await shelf.marks(out) == {CASE: PLAIN, LID: PLAIN}


async def test_a_file_without_a_link_stays_as_it_is(shelf):
    out = await shelf.taken()
    case = shelf.keeps(CASE, qty=2, stl_file_url=None, stl_file_updated_at=NEW)
    shelf.shows(card(), case, shelf.keeps(LID, at=1))
    await shelf.day()
    await shelf.renewed(out)
    assert (await shelf.marks(out))[CASE] == (True, "withheld") and (await shelf.block(out))["can_update"]


@pytest.mark.parametrize(
    ("answer", "why"),
    [(httpx.Response(500), "unreachable"), (httpx.Response(200, text="<!DOCTYPE html>"), "damaged")],
    ids=["no answer", "a page"],
)
async def test_a_failed_new_version_leaves_the_old_file(shelf, answer, why):
    out = await shelf.taken()
    old = await shelf.case()
    shelf.renews(content=answer)
    await shelf.day()
    block = await shelf.renewed(out)
    assert states(block)[CASE] == ("ready", why) and block["can_update"] and not block["can_retry"]
    kept = await shelf.case()
    assert (kept.file_hash, kept.file_path) == (old.file_hash, old.file_path) and await shelf.previous() == []
    shelf.renews()
    assert states(await shelf.renewed(out))[CASE] == ("ready", None)


async def test_a_file_deleted_here_is_loaded_not_replaced(shelf):
    """Deleted while its new version loads: that one is a file of its own."""
    out = await shelf.taken()
    old = await shelf.case()
    shelf.renews()
    await shelf.day()
    go = asyncio.Event()
    shelf.fake.before[place(CASE)] = go.wait
    shelf.said(await shelf.presses(out))
    gone = datetime.now(UTC).replace(tzinfo=None)
    await shelf.db.execute(update(LibraryFile).where(LibraryFile.id == old.id).values(deleted_at=gone))
    await shelf.db.commit()
    go.set()
    block = await shelf.come(out)
    assert states(block)[CASE] == ("ready", None) and not block["can_update"]
    live = await shelf.db.scalar(LibraryFile.active().where(LibraryFile.filename == CASE))
    assert live.id != old.id and block["files"][0]["library_file_id"] == live.id
    assert await shelf.db.scalar(select(LibraryFile.deleted_at).where(LibraryFile.id == old.id)) is not None


async def test_a_folder_no_longer_writable_refuses(shelf, tmp_path):
    await shelf.lies_on_a_share(tmp_path)
    out = await shelf.taken()
    shelf.renews()
    await shelf.day()
    await shelf.becomes_read_only()
    refused(await shelf.presses(out), 409, "drukarmy_folder_unwritable")
    # With another folder chosen the file still lies where nobody may write.
    assert (await shelf.client.put(f"{API}/settings", json={"kind": "own"})).status_code == 200
    assert states(await shelf.renewed(out))[CASE] == ("ready", "refused")
    assert (shelf.share / "W02453 Корпус" / CASE).read_bytes() == stl(CASE)
    # Nor by hand: it is said before anything is compared.
    door, files = f"{FILES}/{(await shelf.case()).id}/versions/stage", {"file": (CASE, stl("another one"))}
    refused(await shelf.client.post(door, files=files), 409, "version_folder_readonly")


async def test_a_share_changed_since_its_scan_asks_for_one(shelf, tmp_path):
    await shelf.lies_on_a_share(tmp_path)
    out = await shelf.taken()
    shelf.renews()
    await shelf.day()
    (shelf.share / "W02453 Корпус" / CASE).write_bytes(stl("чуже"))
    assert states(await shelf.renewed(out))[CASE] == ("ready", "share_changed")
    assert (shelf.share / "W02453 Корпус" / CASE).read_bytes() == stl("чуже")


# --- the right to change the file ---------------------------------------------------------------------


@pytest.mark.parametrize("right", [None, "library:update_own", "library:update_all"])
async def test_a_colleagues_file_needs_the_right_to_change_it(shelf, right):
    _, theirs = await shelf.both(*[right] if right else [])
    old = await shelf.case()
    shelf.renews()
    await shelf.day()
    shelf.acts("colleague")
    shelf.fake.asked.clear()
    block = await shelf.renewed(theirs)
    if right == "library:update_all":
        assert states(block)[CASE] == ("ready", None) and (await shelf.case()).file_hash != old.file_hash
    else:
        assert states(block)[CASE] == ("ready", "no_right") and block["can_update"]
        assert (await shelf.case()).file_hash == old.file_hash and shelf.fetched() == []


async def test_the_right_is_asked_again_before_the_write(shelf):
    _, theirs = await shelf.both("library:update_all")
    old = await shelf.case()
    shelf.renews()
    await shelf.day()
    shelf.acts("colleague")
    go = asyncio.Event()
    shelf.fake.before[place(CASE)] = go.wait
    shelf.said(await shelf.presses(theirs))
    (group,) = await shelf.all(Group, Group.name == "fo_colleague")
    group.permissions = [right for right in group.permissions if right != "library:update_all"]
    await shelf.db.commit()
    go.set()
    assert states(await shelf.come(theirs))[CASE] == ("ready", "no_right")
    assert (await shelf.case()).file_hash == old.file_hash and await shelf.previous() == []


async def test_only_who_took_it_loads_the_new_version(shelf):
    mine, _ = await shelf.both()
    shelf.renews()
    await shelf.day()
    await shelf.joins("third")
    refused(await shelf.presses(mine), 403, "drukarmy_not_yours")
    assert (await shelf.marks(mine))[CASE] == NEWER and not (await shelf.block(mine))["can_update"]
