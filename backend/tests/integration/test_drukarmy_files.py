"""The files of a taken PrintArmy request (spec drukarmy-orders, §2 and §3 step 5).

They are loaded after the order is made, one at a time, by links that live an hour and only in
memory. Each is a library file of its own in the product's folder, whatever the library holds
already. What did not come says so in the order, and its person asks for it again.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from urllib.parse import quote, unquote

import httpx
import pytest
from sqlalchemy import select

from backend.app.i18n import set_language_cache
from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyProductFile
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.product import Product, ProductPart
from backend.app.models.user import User
from backend.app.services import drukarmy, drukarmy_files, model_import
from backend.app.services.drukarmy_files import file_runtime
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_catalog import BIG, SMALL, file
from backend.tests.integration.test_drukarmy_connection import _connect, clock  # noqa: F401
from backend.tests.integration.test_drukarmy_requests import PNG, STORAGE
from backend.tests.integration.test_drukarmy_takes import API, REQUEST, RIGHTS, Farm, card, refused
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def stl(text: str = "корпус") -> bytes:
    """A binary STL without a triangle; the text makes it a file of its own."""
    return text.encode()[:80].ljust(80, b" ") + b"\0\0\0\0"


def place(name: str, at: int = 0) -> str:
    """Where a file's link leads, without its signature."""
    return f"{STORAGE}/{quote(name)}-{at}"


class Depot(Farm):
    """The maker's farm, with PrintArmy's storage behind the links."""

    def keeps(self, name: str, content: bytes | httpx.Response | None = None, qty: int = 1, at: int = 0, **changes):
        """A file in a request's list and what its link gives."""
        if content is None:
            content = stl(name)
        answer = content if isinstance(content, httpx.Response) else httpx.Response(200, content=content)
        self.fake.files[place(name, at)] = answer
        size = None if isinstance(content, httpx.Response) else len(content)
        url = f"{place(name, at)}?X-Amz-Signature=SECRET"
        return file(name, qty, at, **{"stl_file_url": url, "stl_file_byte_size": size, **changes})

    def fetched(self) -> list[str]:
        links = [url.partition("?")[0] for url, _ in self.fake.asked if url.startswith(STORAGE)]
        return [unquote(link).removeprefix(f"{STORAGE}/") for link in links]

    async def take(self, quantity: int = 20, request: int = REQUEST, **wish) -> dict:
        """By somebody who knows of every take there is."""
        return await super().take(quantity, request, known=[take["id"] for take in self.fake.takes], **wish)

    async def come(self, out: dict) -> dict:
        """The order's block once nothing is being loaded any more."""
        await asyncio.wait_for(file_runtime.idle(), 20)
        return await self.block(out)

    async def block(self, out: dict) -> dict | None:
        return self.said(await self.client.get(f"{API}/orders/{out['project_id']}"))

    async def again(self, out: dict) -> dict:
        self.said(await self.client.post(f"{API}/orders/{out['project_id']}/files"))
        return await self.come(out)

    async def files(self) -> list[tuple[str, str | None]]:
        """The library: a name and its folder's."""
        folders = {folder.id: folder.name for folder in await self.all(LibraryFolder)}
        return [(row.filename, folders.get(row.folder_id)) for row in await self.all(LibraryFile)]


@pytest.fixture(autouse=True)
async def runtime():
    set_language_cache("uk")
    file_runtime.start()
    yield
    await file_runtime.stop()
    set_language_cache("en")


def loads_after_the_answer(monkeypatch, client: httpx.AsyncClient) -> None:
    """The tests' database is one connection: a request cannot commit on it while the loader it started reads."""
    answered, send, load = asyncio.Event(), client.send, file_runtime._load

    async def answer(request, **how):
        answered.clear()
        try:
            return await send(request, **how)
        finally:
            answered.set()

    async def after(job):
        await answered.wait()
        await load(job)

    monkeypatch.setattr(client, "send", answer)
    monkeypatch.setattr(file_runtime, "_load", after)


@pytest.fixture
async def depot(committing_client, db_session, takes, clock, monkeypatch):  # noqa: F811
    loads_after_the_answer(monkeypatch, committing_client)
    await _connect(committing_client, takes, clock)
    assert (await committing_client.get(f"{API}/account")).status_code == 200
    depot = Depot(committing_client, db_session, takes)
    depot.shows(card(), depot.keeps("корпус.stl", qty=2), depot.keeps("кришка.stl", at=1))
    takes.asked.clear()
    return depot


def states(block: dict) -> dict[str, tuple[str, str | None]]:
    return {entry["name"]: (entry["state"], entry["error"]) for entry in block["files"]}


READY, LOST = ("ready", None), ("failed", "unreachable")


# --- where they lie -----------------------------------------------------------------------


async def test_the_files_come_into_the_products_folder(depot):
    out = await depot.take()
    block = await depot.come(out)
    assert states(block) == {"корпус.stl": READY, "кришка.stl": READY}
    assert await depot.files() == [("корпус.stl", "W02453 Корпус"), ("кришка.stl", "W02453 Корпус")]
    rows = await depot.all(LibraryFile)
    me = await depot.db.scalar(select(User.id).where(User.username == "test_admin"))
    assert {row.created_by_id for row in rows} == {me}
    assert [entry["library_file_id"] for entry in block["files"]] == [row.id for row in rows]
    copies = await depot.all(DrukArmyFileCopy)
    assert all(copy.da_updated_at is not None for copy in copies)


async def test_the_same_bytes_already_in_the_library_are_stored_again(depot):
    older = await depot.client.post(
        "/api/v1/library/files", files={"file": ("давній.stl", stl("корпус.stl"), "application/octet-stream")}
    )
    await depot.come(await depot.take())
    older, case, _ = await depot.all(LibraryFile)
    assert older.file_hash == case.file_hash and older.id != case.id
    assert await depot.files() == [
        ("давній.stl", None),
        ("корпус.stl", "W02453 Корпус"),
        ("кришка.stl", "W02453 Корпус"),
    ]


async def test_two_files_with_the_same_bytes_are_two_rows(depot):
    depot.shows(card(), depot.keeps("лівий.stl", stl("гак")), depot.keeps("правий.stl", stl("гак"), at=1))
    await depot.come(await depot.take())
    assert [name for name, _ in await depot.files()] == ["лівий.stl", "правий.stl"]


async def test_a_file_two_variants_need_moves_to_the_products_folder(depot):
    screw, small, big = depot.keeps("гвинт.stl"), depot.keeps("малий.stl", at=1), depot.keeps("великий.stl", at=2)
    depot.shows(card(variant=SMALL), screw, small)
    await depot.come(await depot.take())
    assert await depot.files() == [("гвинт.stl", "600, чорний"), ("малий.stl", "600, чорний")]
    depot.shows(card(7, variant=BIG), screw, big)
    depot.fake.asked.clear()
    block = await depot.come(await depot.take(request=7))
    assert await depot.files() == [
        ("гвинт.stl", "W02453 Корпус"),
        ("малий.stl", "600, чорний"),
        ("великий.stl", "1200, чорний"),
    ]
    assert depot.fetched() == ["великий.stl-2"]
    assert states(block) == {"гвинт.stl": READY, "великий.stl": READY}


async def test_a_file_moved_or_deleted_while_the_order_was_made_is_left_alone(depot, monkeypatch):
    """The order is made first and its files find their place after it: whatever a person did in between stands."""
    screw, nut = depot.keeps("гвинт.stl"), depot.keeps("гайка.stl", at=1)
    depot.shows(card(variant=SMALL), screw, nut)
    await depot.come(await depot.take())
    start = drukarmy_files.start

    async def after_a_person(db, da_product_id, job):
        first, second = await depot.all(LibraryFile)
        first.folder_id = None
        second.deleted_at = datetime.now(UTC).replace(tzinfo=None)
        small = second.folder_id
        await depot.db.commit()
        await start(db, da_product_id, job)
        assert [row.folder_id for row in await depot.all(LibraryFile)] == [None, small]

    monkeypatch.setattr(drukarmy_files, "start", after_a_person)
    depot.shows(card(7, variant=BIG), screw, nut)
    await depot.come(await depot.take(request=7))


async def test_a_file_that_did_not_move_moves_at_the_next_look(depot, monkeypatch):
    screw = depot.keeps("гвинт.stl")
    depot.shows(card(variant=SMALL), screw)
    await depot.come(await depot.take())
    depot.shows(card(7, variant=BIG), screw)
    with monkeypatch.context() as broken:
        broken.setattr(drukarmy_files, "_put", _refused)
        out = await depot.take(request=7)
    assert states(await depot.come(out)) == {"гвинт.stl": READY}  # the order is there all the same
    assert await depot.files() == [("гвинт.stl", "600, чорний")]
    await depot.again(out)
    assert await depot.files() == [("гвинт.stl", "W02453 Корпус")]


async def _refused(*_):
    raise RuntimeError("the database said no")


async def test_a_file_a_person_moved_stays_where_they_put_it(depot):
    screw = depot.keeps("гвинт.stl")
    depot.shows(card(variant=SMALL), screw)
    await depot.come(await depot.take())
    mine = LibraryFolder(name="Моє")
    depot.db.add(mine)
    await depot.db.flush()
    (row,) = await depot.all(LibraryFile)
    row.folder_id = mine.id
    await depot.db.commit()
    depot.shows(card(7, variant=BIG), screw)
    await depot.come(await depot.take(request=7))
    assert await depot.files() == [("гвинт.stl", "Моє")]


async def test_a_second_variant_taken_while_the_first_loads_shares_its_file(depot):
    screw = depot.keeps("гвинт.stl")
    go = asyncio.Event()
    depot.fake.before[place("гвинт.stl")] = go.wait
    depot.shows(card(variant=SMALL), screw)
    await depot.take()
    depot.shows(card(7, variant=BIG), screw)
    out = await depot.take(request=7)
    assert states(await depot.block(out)) == {"гвинт.stl": ("loading", None)}
    go.set()
    assert states(await depot.come(out)) == {"гвинт.stl": READY}
    assert await depot.files() == [("гвинт.stl", "W02453 Корпус")]


async def test_a_file_that_has_just_come_is_no_new_version(depot, monkeypatch):
    depot.shows(card(), depot.keeps("гвинт.stl"))
    go, here, bring = asyncio.Event(), asyncio.Event(), file_runtime._bring

    async def and_its_picture(job, wanted):
        await bring(job, wanted)
        here.set()
        await go.wait()

    monkeypatch.setattr(file_runtime, "_bring", and_its_picture)
    out = await depot.take()
    await asyncio.wait_for(here.wait(), 20)
    (file,) = (await depot.block(out))["files"]
    assert (file["state"], file["updating"]) == ("ready", False)
    go.set()
    await depot.come(out)


async def test_two_people_with_different_folders_get_a_copy_each_under_one_name(depot):
    first = await depot.take()
    await depot.come(first)
    auth, other = await _make_user(depot.client, username="da_maker", permissions=[*RIGHTS, "orders:read"])
    depot.client.headers.update(auth)
    await _connect(depot.client, depot.fake, depot.fake.clock)
    second = await depot.take(4)
    assert states(await depot.come(second)) == {"корпус.stl": READY, "кришка.stl": READY}
    rows = await depot.all(LibraryFile)
    assert [row.filename for row in rows] == ["корпус.stl", "кришка.stl"] * 2
    assert len({row.folder_id for row in rows}) == 2 and rows[-1].created_by_id == other
    assert len(await depot.all(Product)) == 1 and len(await depot.all(ProductPart)) == 2


@pytest.mark.parametrize(
    ("right", "changed", "fetched"),
    [
        ("library:read_all", False, []),
        ("library:read_own", False, ["корпус.stl-0", "кришка.stl-1"]),
        ("library:read_all", True, ["корпус.stl-0"]),
    ],
    ids=["seen", "unseen", "older"],
)
async def test_who_shares_the_folder_shares_the_files_in_it(depot, right, changed, fetched):
    """A colleague's file the person may not see does not exist for them, and an older one is not theirs."""
    await depot.client.put(f"{API}/settings", json={"kind": "shared"})
    await depot.come(await depot.take())
    auth, _ = await _make_user(depot.client, username="da_maker", permissions=[*RIGHTS, "orders:read", right])
    depot.client.headers.update(auth)
    await _connect(depot.client, depot.fake, depot.fake.clock)
    await depot.client.put(f"{API}/settings", json={"kind": "shared"})
    if changed:
        case = depot.keeps("корпус.stl", stl("нова версія"), qty=2, stl_file_updated_at="2026-12-20T10:00:00Z")
        depot.shows(card(), case, depot.keeps("кришка.stl", at=1))
    depot.fake.asked.clear()
    block = await depot.come(await depot.take(4))
    assert states(block) == {"корпус.stl": READY, "кришка.stl": READY}
    assert depot.fetched() == fetched and len(await depot.all(LibraryFile)) == 2 + len(fetched)
    assert {folder for _, folder in await depot.files()} == {"W02453 Корпус"}


async def test_on_a_share_a_file_two_variants_need_stays_where_it_is(depot, tmp_path):
    """Its place there is a path: only the library's own move would take it along."""
    root = LibraryFolder(name="NAS", is_external=True, external_path=str(tmp_path), shared=True)
    depot.db.add(root)
    await depot.db.commit()
    await depot.client.put(f"{API}/settings", json={"kind": "picked", "folder_id": root.id})
    screw = depot.keeps("гвинт.stl")
    depot.shows(card(variant=SMALL), screw)
    await depot.come(await depot.take())
    depot.shows(card(7, variant=BIG), screw)
    assert states(await depot.come(await depot.take(request=7))) == {"гвинт.stl": READY}
    assert await depot.files() == [("гвинт.stl", "600, чорний")]
    assert (tmp_path / "W02453 Корпус" / "600, чорний" / "гвинт.stl").is_file()


# --- taken again ----------------------------------------------------------------------------


async def test_what_is_here_is_not_fetched_again(depot):
    await depot.come(await depot.take())
    depot.fake.asked.clear()
    block = await depot.come(await depot.take(4))
    assert depot.fetched() == [] and states(block) == {"корпус.stl": READY, "кришка.stl": READY}


async def test_a_file_in_the_trash_is_fetched_again(depot):
    out = await depot.take()
    await depot.come(out)
    (await depot.all(LibraryFile))[0].deleted_at = datetime.now(UTC).replace(tzinfo=None)
    await depot.db.commit()
    block = await depot.block(out)
    assert states(block)["корпус.stl"] == ("failed", "deleted") and block["can_retry"]
    assert block["files"][0]["library_file_id"] is None
    assert states(await depot.again(out)) == {"корпус.stl": READY, "кришка.stl": READY}
    assert len(await depot.all(LibraryFile)) == 3


# --- what does not come -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "size", "error"),
    [
        (httpx.Response(302, headers={"Location": "http://169.254.169.254/latest"}), 84, "unreachable"),
        (httpx.Response(403, text="<Error>expired</Error>"), 84, "unreachable"),
        (httpx.Response(200, text="<!DOCTYPE html><title>Sign in</title>"), None, "damaged"),
        (httpx.Response(200, content=stl()[:42]), 84, "damaged"),
        (httpx.Response(200, content=stl() * 2), 84, "damaged"),
        (httpx.Response(200, content=b""), None, "damaged"),
    ],
    ids=["redirect", "forbidden", "html", "half", "twice", "empty"],
)
async def test_what_is_no_file_never_enters_the_library(depot, answer, size, error):
    depot.shows(card(), depot.keeps("корпус.stl", answer, stl_file_byte_size=size))
    block = await depot.come(await depot.take())
    assert states(block) == {"корпус.stl": ("failed", error)} and block["can_retry"]
    (copy,) = await depot.all(DrukArmyFileCopy)
    assert (copy.state, copy.library_file_id) == ("failed", None)
    assert await depot.all(LibraryFile) == []
    assert not any(url.startswith("http://169") for url, _ in depot.fake.asked)
    assert list(model_import.staging_dir().iterdir()) == []


async def test_a_file_without_a_size_has_a_limit(depot, monkeypatch):
    monkeypatch.setattr(drukarmy_files, "MAX_FILE_BYTES", 80)
    big = depot.keeps("корпус.stl", httpx.Response(200, content=stl()))
    depot.shows(card(), big, depot.keeps("кришка.stl", at=1))
    block = await depot.come(await depot.take())
    assert states(block) == {"корпус.stl": ("failed", "too_large"), "кришка.stl": ("failed", "too_large")}
    assert depot.fetched() == ["корпус.stl-0"]  # the other one said its size


async def test_what_the_library_takes_from_nobody_is_refused_here_too(depot):
    depot.shows(card(), depot.keeps("корпус.3mf", b"solid nothing of the kind"), depot.keeps("готовий.gcode", at=1))
    block = await depot.come(await depot.take())
    assert states(block) == {"корпус.3mf": ("failed", "damaged"), "готовий.gcode": ("failed", "unsupported")}


async def test_one_failed_file_does_not_stop_the_rest(depot):
    depot.fake.files[place("корпус.stl")] = httpx.Response(500)
    out = await depot.take()
    assert states(await depot.come(out)) == {"корпус.stl": LOST, "кришка.stl": READY}


async def test_a_full_disk_is_said(depot, monkeypatch):
    def full(_size):
        raise model_import.storage_full()

    monkeypatch.setattr(drukarmy_files, "ensure_space", full)
    assert states(await depot.come(await depot.take()))["корпус.stl"] == ("failed", "storage_full")


async def test_a_file_drukarmy_gives_no_link_for_is_withheld(depot):
    depot.shows(card(), depot.keeps("корпус.stl", stl_file_url=None), depot.keeps("кришка.stl", at=1))
    out = await depot.take()
    block = await depot.come(out)
    assert states(block) == {"корпус.stl": ("withheld", None), "кришка.stl": READY}
    depot.shows(card(), depot.keeps("корпус.stl"), depot.keeps("кришка.stl", at=1))
    assert states(await depot.again(out)) == {"корпус.stl": READY, "кришка.stl": READY}


async def test_a_name_taken_on_the_share_is_said_and_nothing_is_written_over(depot, tmp_path):
    share = tmp_path / "nas"
    (share / "W02453 Корпус").mkdir(parents=True)
    (share / "W02453 Корпус" / "корпус.stl").write_bytes(b"mine")
    root = LibraryFolder(name="NAS", is_external=True, external_path=str(share), shared=True)
    depot.db.add(root)
    await depot.db.commit()
    assert (await depot.client.put(f"{API}/settings", json={"kind": "picked", "folder_id": root.id})).status_code == 200
    block = await depot.come(await depot.take())
    assert states(block) == {"корпус.stl": ("failed", "name_taken"), "кришка.stl": READY}
    assert (share / "W02453 Корпус" / "корпус.stl").read_bytes() == b"mine"
    assert (share / "W02453 Корпус" / "кришка.stl").read_bytes() == stl("кришка.stl")


# --- the pictures ------------------------------------------------------------------------------


def pictured(*names: str, **changes) -> dict:
    request = card(**changes)
    images = [{"content_type": "image/png", "url": f"{STORAGE}/{name}?X-Amz-Signature=SECRET"} for name in names]
    request["product"] = {**request["product"], "pressman_main_image": images[0], "pressman_images": images[1:]}
    return request


async def test_pictures_come_only_to_a_product_just_made_and_never_fail_the_files(depot):
    depot.fake.files[f"{STORAGE}/one"] = httpx.Response(200, content=PNG)
    depot.fake.files[f"{STORAGE}/two"] = httpx.Response(200, text="<svg onload=alert(1)>")
    depot.shows(pictured("one", "two", "gone"), depot.keeps("корпус.stl"))
    assert states(await depot.come(await depot.take())) == {"корпус.stl": READY}
    (product,) = await depot.all(Product)
    (picture,) = product.attachments
    assert (picture["category"], picture["source"], picture["size"]) == ("pictures", "import", len(PNG))
    shown = await depot.client.get(f"/api/v1/products/{product.id}/attachments/{picture['filename']}")
    assert shown.content == PNG
    await depot.take(4)
    await asyncio.wait_for(file_runtime.idle(), 20)
    assert depot.fetched().count("one") == 1


# --- again ----------------------------------------------------------------------------------------


async def test_retry_reads_fresh_links_and_fetches_only_what_is_missing(depot):
    depot.fake.files[place("корпус.stl")] = httpx.Response(403)
    out = await depot.take()
    await depot.come(out)
    fresh = depot.keeps("корпус.stl", qty=2, stl_file_url=f"{STORAGE}/fresh?X-Amz-Signature=SECRET")
    depot.fake.files[f"{STORAGE}/fresh"] = httpx.Response(200, content=stl("корпус.stl"))
    depot.shows(card(), fresh, depot.keeps("кришка.stl", at=1))
    depot.fake.asked.clear()
    block = await depot.again(out)
    assert depot.fetched() == ["fresh"]
    assert states(block) == {"корпус.stl": READY, "кришка.stl": READY} and not block["can_retry"]
    assert len(await depot.all(DrukArmyFileCopy)) == len(await depot.all(DrukArmyProductFile)) == 2
    assert depot.fake.posts == [{"request_id": REQUEST, "reserved_quantity": 20}]


async def test_two_presses_of_retry_fetch_once(depot):
    """The second comes while the first one's file is on its way; two at one moment are PostgreSQL's to show."""
    out, under_way, goes_on = await _not_loaded(depot), asyncio.Event(), asyncio.Event()

    async def slowly():
        under_way.set()
        await goes_on.wait()

    async def press():
        depot.said(await depot.client.post(f"{API}/orders/{out['project_id']}/files"))

    depot.fake.before[place("корпус.stl")] = slowly
    await press()
    await asyncio.wait_for(under_way.wait(), 20)
    await press()
    goes_on.set()
    await depot.come(out)
    assert depot.fetched() == ["корпус.stl-0"]


async def _not_loaded(depot) -> dict:
    """An order whose file did not come, and would come now."""
    depot.fake.files[place("корпус.stl")] = httpx.Response(500)
    out = await depot.take()
    await depot.come(out)
    depot.keeps("корпус.stl")
    depot.fake.asked.clear()
    return out


async def test_retry_knows_a_file_renamed_there_and_one_taken_off_the_list(depot):
    for name, at in (("корпус.stl", 0), ("кришка.stl", 1)):
        depot.fake.files[place(name, at)] = httpx.Response(500)
    out = await depot.take()
    await depot.come(out)
    depot.shows(card(), depot.keeps("корпус v2.stl", qty=2), depot.keeps("інше.stl", at=5))
    assert states(await depot.again(out)) == {"корпус.stl": READY, "кришка.stl": ("withheld", None)}
    assert await depot.files() == [("корпус.stl", "W02453 Корпус")]


async def test_retry_when_drukarmy_closed_the_list(depot):
    depot.fake.files[place("корпус.stl")] = httpx.Response(500)
    out = await depot.take()
    await depot.come(out)
    depot.fake.answers[f"/api/requests/{REQUEST}/print_specs"] = depot.fake.error(404, "not_found")
    assert states(await depot.again(out)) == {"корпус.stl": ("withheld", None), "кришка.stl": READY}


async def test_retry_makes_a_deleted_folder_anew(depot):
    out = await depot.take()
    await depot.come(out)
    root = (await depot.all(LibraryFolder))[0]
    assert (await depot.client.delete(f"/api/v1/library/folders/{root.id}")).status_code == 200
    assert states(await depot.again(out)) == {"корпус.stl": READY, "кришка.stl": READY}
    assert [folder for _, folder in await depot.files() if folder][-2:] == ["W02453 Корпус"] * 2


async def test_retry_after_another_account_was_connected_is_refused_in_words(depot):
    depot.fake.files[place("корпус.stl")] = httpx.Response(500)
    out = await depot.take()
    before = states(await depot.come(out))
    await depot.client.post(f"{API}/disconnect")
    depot.fake.user = {**depot.fake.user, "code": "other"}
    await _connect(depot.client, depot.fake, depot.fake.clock)
    depot.fake.asked.clear()
    refused(await depot.client.post(f"{API}/orders/{out['project_id']}/files"), 409, "drukarmy_other_account")
    assert states(await depot.block(out)) == before
    assert not any("print_specs" in path for path, _ in depot.fake.asked)


async def test_only_who_took_it_asks_again(depot):
    out = await depot.take()
    await depot.come(out)
    auth, _ = await _make_user(depot.client, username="da_other", permissions=[*RIGHTS, "orders:read"])
    resp = await depot.client.post(f"{API}/orders/{out['project_id']}/files", headers=auth)
    refused(resp, 403, "drukarmy_not_yours")
    auth, _ = await _make_user(depot.client, username="da_reader", permissions=["orders:read"])
    resp = await depot.client.post(f"{API}/orders/{out['project_id']}/files", headers=auth)
    assert resp.status_code == 403


async def test_an_ordinary_order_has_no_block(depot):
    by_hand = (await depot.client.post("/api/v1/projects/", json={"name": "Власне"})).json()
    assert await depot.block({"project_id": by_hand["id"]}) is None
    assert (await depot.client.post(f"{API}/orders/{by_hand['id']}/files")).status_code == 404


# --- the process ends ----------------------------------------------------------------------------------


async def test_after_a_restart_the_files_wait_for_a_person(depot):
    depot.fake.before[place("корпус.stl")] = asyncio.Event().wait
    out = await depot.take()
    assert states(await depot.block(out)) == {"корпус.stl": ("loading", None), "кришка.stl": ("waiting", None)}
    await file_runtime.stop()
    assert list(model_import.staging_dir().iterdir()) == []
    depot.fake.before.clear()
    depot.fake.asked.clear()
    file_runtime.start()
    block = await depot.come(out)
    assert states(block) == dict.fromkeys(("корпус.stl", "кришка.stl"), ("failed", "interrupted"))
    assert block["can_retry"] and depot.fake.asked == []
    assert states(await depot.again(out)) == {"корпус.stl": READY, "кришка.stl": READY}


async def test_a_file_stands_in_its_order_from_the_moment_it_is_in_the_library(depot, monkeypatch):
    """Its picture is drawn after that, and a process that ends meanwhile leaves no second file to be loaded."""
    drawing = asyncio.Event()

    async def draw(*_args, **_kwargs):
        drawing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("backend.app.api.routes.library.generate_library_preview", draw)
    monkeypatch.setattr("backend.app.api.routes.library.MIN_USABLE_STL_BYTES", 1)
    out = await depot.take()
    await asyncio.wait_for(drawing.wait(), 20)
    await file_runtime.stop()
    assert states(await depot.block(out)) == {"корпус.stl": READY, "кришка.stl": ("failed", "interrupted")}
    assert await depot.files() == [("корпус.stl", "W02453 Корпус")]


async def test_a_restore_waits_for_the_download_and_admits_no_other(depot):
    under_way, go = asyncio.Event(), asyncio.Event()

    async def slowly():
        under_way.set()
        await go.wait()

    depot.fake.before[place("корпус.stl")] = slowly
    out = await depot.take()
    await asyncio.wait_for(under_way.wait(), 20)
    file_runtime.close_admission()
    assert not await file_runtime.quiesce_for_restore(0.05)
    go.set()
    assert await file_runtime.quiesce_for_restore(20)
    assert states(await depot.block(out)) == {"корпус.stl": READY, "кришка.stl": ("failed", "interrupted")}
    depot.fake.asked.clear()
    more = await depot.take(4)
    assert states(await depot.come(more))["кришка.stl"] == ("failed", "interrupted")
    assert depot.fetched() == []


async def test_who_may_not_upload_any_more_gets_nothing(depot):
    auth, user_id = await _make_user(depot.client, username="da_maker", permissions=[*RIGHTS, "orders:read"])
    admin = dict(depot.client.headers)
    depot.client.headers.update(auth)
    await _connect(depot.client, depot.fake, depot.fake.clock)
    go = asyncio.Event()
    depot.fake.before[place("корпус.stl")] = go.wait
    out = await depot.take()
    depot.client.headers.update(admin)
    assert (await depot.client.patch(f"/api/v1/users/{user_id}", json={"is_active": False})).status_code == 200
    go.set()
    assert states(await depot.come(out)) == dict.fromkeys(("корпус.stl", "кришка.stl"), ("failed", "refused"))
    assert await depot.all(LibraryFile) == []


async def test_who_took_it_is_deleted_and_the_files_are_not_said_to_be(depot):
    """Their copies went with them, the library's files did not: nothing is known of these any more."""
    auth, user_id = await _make_user(depot.client, username="da_maker", permissions=[*RIGHTS, "orders:read"])
    admin = dict(depot.client.headers)
    depot.client.headers.update(auth)
    await _connect(depot.client, depot.fake, depot.fake.clock)
    out = await depot.take()
    await depot.come(out)
    depot.client.headers.update(admin)
    assert (await depot.client.delete(f"/api/v1/users/{user_id}?delete_items=false")).status_code == 204
    block = await depot.block(out)
    assert states(block) == dict.fromkeys(("корпус.stl", "кришка.stl"), ("unknown", None))
    assert (block["taken_by"], block["mine"], block["can_retry"]) == (None, False, False)
    assert len(await depot.files()) == 2


# --- what is said --------------------------------------------------------------------------------------


async def test_no_link_is_logged_or_answered(depot, caplog):
    caplog.set_level(logging.DEBUG)
    depot.fake.files[place("корпус.stl")] = httpx.Response(500)
    depot.fake.before[place("кришка.stl", 1)] = _broken
    out = await depot.take()
    block = await depot.come(out)
    assert {state for state, _ in states(block).values()} == {"failed"}
    assert "Signature" not in caplog.text and "SECRET" not in caplog.text
    assert "Signature" not in str(block)


async def _broken():
    raise RuntimeError("the transport broke")


async def test_the_block_hides_nothing_an_order_reader_may_see_and_names_no_address(depot):
    depot.shows(card(variant=SMALL), depot.keeps("корпус.stl", qty=2, layer_height="0.2"))
    out = await depot.take()
    mine = await depot.come(out)
    auth, _ = await _make_user(depot.client, username="da_reader", permissions=["orders:read", "library:read_own"])
    depot.client.headers.update(auth)
    theirs = await depot.block(out)  # ``said`` looks for the address
    assert (mine["mine"], theirs["mine"], theirs["can_retry"]) == (True, False, False)
    assert theirs["request_id"] == REQUEST and theirs["taken_by"] == "test_admin"
    assert theirs["url"] == "https://app.drukarmy.org.ua/print-tasks/61719"
    assert [option["value"]["uk"] for option in theirs["options"]] == ["600", "чорний"]
    (entry,) = theirs["files"]
    assert (entry["qty"], entry["state"], entry["params"]["layer_height"]) == (2, "ready", 0.2)
    assert set(entry["params"]["source"]) == {"from", "updated_at"}
    # By this number the page puts the file into its print group, of which the reader learns no more.
    door = f"/api/v1/projects/{out['project_id']}/print-groups"
    ((group,),) = [line["groups"] for line in (await depot.client.get(door)).json()["lines"]]
    assert [file["drukarmy_file"] for part in group["parts"] for file in part["files"]] == [entry["id"]]
    # The file is in the maker's own folder: the reader gets no number to open it by.
    assert entry["library_file_id"] is None and mine["files"][0]["library_file_id"] is not None
    auth, _ = await _make_user(depot.client, username="da_nobody", permissions=["library:read_all"])
    assert (await depot.client.get(f"{API}/orders/{out['project_id']}", headers=auth)).status_code == 403


async def test_a_deleted_library_file_offers_to_load_it_again(depot):
    out = await depot.take()
    await depot.come(out)
    (first, _) = await depot.all(LibraryFile)
    await drukarmy_files.detach_library_file(depot.db, first.id)
    await depot.db.commit()
    assert states(await depot.block(out))["корпус.stl"] == ("failed", "deleted")


async def test_the_link_is_no_part_of_what_a_job_shows():
    wanted = drukarmy_files.Wanted(1, "a.stl", 84, f"{STORAGE}/a?X-Amz-Signature=SECRET")
    assert "SECRET" not in repr(wanted)
    assert drukarmy.is_storage_link(wanted.url)
