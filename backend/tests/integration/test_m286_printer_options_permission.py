"""m286 gives ``printers:options`` to whoever held the options before it: no person loses a button."""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.migrations import m286_printer_options_permission as m286
from backend.app.models.group import Group

OPTIONS = "printers:options"


@pytest_asyncio.fixture
async def session_factory(test_engine):
    yield async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


async def _perms(session_factory, name: str) -> list[str]:
    async with session_factory() as db:
        return list((await db.execute(select(Group.permissions).where(Group.name == name))).scalar_one() or [])


@pytest.mark.asyncio
async def test_groups_that_edit_printers_and_administrators_get_the_options(session_factory):
    async with session_factory() as db:
        db.add_all(
            [
                Group(name="Administrators", description="", is_system=True, permissions=["printers:read"]),
                Group(name="Operators", description="", is_system=True, permissions=["printers:update"]),
                Group(name="Viewers", description="", is_system=True, permissions=["printers:read"]),
                Group(name="ShopFloor", description="custom", is_system=False, permissions=["printers:update"]),
            ]
        )
        await db.commit()

    await m286.seed(session_factory)

    for name in ("Administrators", "Operators", "ShopFloor"):
        assert OPTIONS in await _perms(session_factory, name), name
    assert OPTIONS not in await _perms(session_factory, "Viewers")
    assert "printers:update" in await _perms(session_factory, "ShopFloor")


@pytest.mark.asyncio
async def test_a_second_run_adds_nothing(session_factory):
    async with session_factory() as db:
        db.add(Group(name="Operators", description="", is_system=True, permissions=["printers:update"]))
        await db.commit()

    await m286.seed(session_factory)
    await m286.seed(session_factory)

    assert (await _perms(session_factory, "Operators")).count(OPTIONS) == 1
