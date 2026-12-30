"""Projects assembled before BamDude read their contents get them once, in the background
(spec drukarmy-prepare §2)."""

from __future__ import annotations

import zipfile

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.models.library import LibraryFile
from backend.app.models.product import ProductPart
from backend.app.services import assembly_objects_backfill as backfill
from backend.app.services.assembly_objects_backfill import AssembledSummary, backfill_assembly_objects
from backend.tests.integration.order_shop import Shop, shop, storage  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
def sessions(shop: Shop):  # noqa: F811
    return async_sessionmaker(shop.db.bind, class_=AsyncSession, expire_on_commit=False)


async def forget(shop: Shop, file: LibraryFile, **values) -> None:  # noqa: F811
    """The file as an earlier BamDude left it."""
    kept = {key: value for key, value in file.file_metadata.items() if key != "assembly_objects"}
    await shop.db.execute(update(LibraryFile).where(LibraryFile.id == file.id).values(file_metadata=kept, **values))
    await shop.db.commit()


async def stored(shop: Shop, file: LibraryFile) -> dict:  # noqa: F811
    return await shop.db.scalar(select(LibraryFile.file_metadata).where(LibraryFile.id == file.id))


async def test_an_earlier_project_is_filled_once(shop: Shop, sessions):  # noqa: F811
    file = await shop.assembled({"body.stl": 2, "lid.stl": 1}, folder=shop.linked)
    before = file.file_metadata
    await forget(shop, file)
    assert (await shop.recipes())[0][2].yield_by_part == {}
    assert await backfill_assembly_objects(sessions) == AssembledSummary(scanned=1, filled=1)
    assert await stored(shop, file) == before
    assert (await shop.recipes())[0][2].yield_by_part == {shop.body.id: 2, shop.lid.id: 1}
    assert await backfill_assembly_objects(sessions) == AssembledSummary()


async def test_no_part_appears(shop: Shop, sessions):  # noqa: F811
    file = await shop.assembled({"body.stl": 2, "lid.stl": 1}, folder=shop.linked)
    await forget(shop, file)
    await shop.db.delete(await shop.db.get(ProductPart, shop.lid.id))
    await shop.db.commit()
    assert (await backfill_assembly_objects(sessions)).filled == 1
    assert await shop.parts() == ["body"]


async def test_an_unreachable_disk_waits_for_the_next_start(shop: Shop, sessions, storage):  # noqa: F811
    file = await shop.assembled({"body.stl": 2})
    await forget(shop, file)
    before, path = await stored(shop, file), storage / file.file_path
    path.rename(aside := path.with_suffix(".aside"))
    assert await backfill_assembly_objects(sessions) == AssembledSummary(scanned=1, unreachable=1)
    assert await stored(shop, file) == before
    aside.rename(path)
    assert await backfill_assembly_objects(sessions) == AssembledSummary(scanned=1, filled=1)


async def test_an_unreadable_file_is_not_asked_again(shop: Shop, sessions, storage):  # noqa: F811
    file = await shop.assembled({"body.stl": 2})
    await forget(shop, file)
    (storage / file.file_path).write_bytes(b"no archive at all")
    assert await backfill_assembly_objects(sessions) == AssembledSummary(scanned=1, unreadable=1)
    assert (await stored(shop, file))["assembly_objects"] == {}
    assert await backfill_assembly_objects(sessions) == AssembledSummary()


async def test_a_file_rewritten_meanwhile_keeps_its_own(shop: Shop, sessions, monkeypatch):  # noqa: F811
    file = await shop.assembled({"body.stl": 2})
    await forget(shop, file)
    kept, listed = await stored(shop, file), backfill._earlier

    async def then_rewritten(session_factory):
        found = await listed(session_factory)
        await shop.db.execute(update(LibraryFile).where(LibraryFile.id == file.id).values(file_hash="f" * 64))
        await shop.db.commit()
        return found

    monkeypatch.setattr(backfill, "_earlier", then_rewritten)
    assert await backfill_assembly_objects(sessions) == AssembledSummary(scanned=1)
    assert await stored(shop, file) == kept


async def test_a_file_in_the_trash_is_left_alone(shop: Shop, sessions):  # noqa: F811
    from datetime import datetime, timezone

    file = await shop.assembled({"body.stl": 2})
    await forget(shop, file, deleted_at=datetime.now(timezone.utc).replace(tzinfo=None))
    assert await backfill_assembly_objects(sessions) == AssembledSummary()


async def test_only_marked_files_are_opened(shop: Shop, sessions, monkeypatch):  # noqa: F811
    await shop.sliced({"body.stl": 1})
    await shop.linked_file("plain.3mf", "3mf", file_metadata={"layer_height": 0.2})
    await shop.linked_file("nothing.3mf", "3mf", file_metadata=None)
    await shop.linked_file("sliced here.3mf", "3mf", file_metadata={"assembled": True, "has_sliced_gcode": True})
    opened: list = []
    monkeypatch.setattr(zipfile, "ZipFile", lambda *args, **_kwargs: opened.append(args) or 1 / 0)
    assert await backfill_assembly_objects(sessions) == AssembledSummary()
    assert opened == []
