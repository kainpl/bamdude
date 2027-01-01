"""PrintArmy's files on PostgreSQL: the same cases."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event, select

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.app.core import database, db_dialect
from backend.app.models.library import LibraryFile
from backend.app.models.product import Product
from backend.app.services import drukarmy_files
from backend.app.services.library_delete_scope import lock_library
from backend.app.services.product_gate import product_gate
from backend.tests.integration.test_drukarmy_catalog import BIG, SMALL
from backend.tests.integration.test_drukarmy_files import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_files import _not_loaded, clock, depot, runtime, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import card
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db_dialect, "is_postgres", lambda: True)  # ``upsert_setting`` asks the configured URL
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def test_two_presses_at_one_moment_fetch_once(depot):  # noqa: F811
    out = await _not_loaded(depot)
    await asyncio.gather(depot.again(out), depot.again(out))
    assert depot.fetched() == ["корпус.stl-0"]


async def test_a_file_moves_while_its_new_version_is_written(depot, monkeypatch):  # noqa: F811
    """Whoever writes a file's version holds the file and waits for its products. An order that held the product and
    waited for the file, to put it into the product's folder, was the other half of a deadlock: one of them lost."""
    screw = depot.keeps("гвинт.stl")
    depot.shows(card(variant=SMALL), screw)
    await depot.come(await depot.take())
    async with database.async_session() as db:
        file_id, product_id = await db.scalar(select(LibraryFile.id)), await db.scalar(select(Product.id))
    held, plan = asyncio.Event(), drukarmy_files.plan
    gate_wanted = asyncio.Event()

    async def planned(*args, **how):
        held.set()  # the order holds the product by now
        await gate_wanted.wait()
        return await plan(*args, **how)

    async def write_a_version():
        await held.wait()
        async with database.async_session() as db:
            row = (await lock_library(db, [file_id]))[file_id]
            asyncio.get_running_loop().call_later(0.5, gate_wanted.set)
            await product_gate(db, [product_id])
            row.file_size = 777
            await db.commit()

    monkeypatch.setattr(drukarmy_files, "plan", planned)
    depot.shows(card(7, variant=BIG), screw)
    out, _ = await asyncio.wait_for(asyncio.gather(depot.take(request=7), write_a_version()), 60)
    await depot.come(out)
    assert await depot.files() == [("гвинт.stl", "W02453 Корпус")]
    assert [row.file_size for row in await depot.all(LibraryFile)] == [777]
