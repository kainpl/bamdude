"""m345: the sessions there are stay home ones, the access stays off, and an update has a right of its own."""

from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.auth_lifetime import VerifiedOutcome, capture_account, stage_session
from backend.app.core.config import settings
from backend.app.migrations import m345_remote_access as m345
from backend.app.models.auth_session import AuthSession
from backend.app.models.cloud_link import CLOUD_LINK_ROW_ID, CloudLink
from backend.app.models.group import Group
from backend.app.models.user import User

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def old_db(db_session, test_engine, monkeypatch):
    """The tables as m344 left them, with a session, a pairing and groups in them."""
    monkeypatch.setattr(settings, "database_url", test_engine.url.render_as_string(hide_password=False))
    user = User(username="old", role="admin", is_active=True)
    db_session.add_all(
        [
            user,
            CloudLink(id=CLOUD_LINK_ROW_ID, enabled=True),
            Group(name="Keepers", permissions=["settings:read", "settings:update"], is_system=False),
            Group(name="Viewers", permissions=["settings:read"], is_system=False),
            Group(name="Nobody", permissions=None, is_system=False),
        ]
    )
    await db_session.flush()
    await stage_session(db_session, VerifiedOutcome(capture_account(user), "local"), remember_me=False, remote=False)
    await db_session.commit()
    async with test_engine.begin() as conn:
        await conn.exec_driver_sql("ALTER TABLE auth_sessions DROP COLUMN remote")
        for column in ("remote_enabled", "remote_off_reason", "remote_actions", "remote_end_told"):
            await conn.exec_driver_sql(f"ALTER TABLE cloud_link DROP COLUMN {column}")
    return test_engine


async def test_what_was_there_stays_as_it_was(old_db):
    for _ in range(2):  # a second run changes nothing
        async with old_db.begin() as conn:
            await m345.upgrade(conn)
        await m345.seed(async_sessionmaker(old_db, class_=AsyncSession))
    async with AsyncSession(old_db) as db:
        session = (await db.execute(select(AuthSession))).scalar_one()
        assert session.remote is False
        link = await db.get(CloudLink, CLOUD_LINK_ROW_ID)
        assert (link.enabled, link.remote_enabled, link.remote_actions) == (True, False, None)
        assert (link.remote_off_reason, link.remote_end_told) == (None, None)
        rights = {g.name: g.permissions for g in (await db.execute(select(Group))).scalars()}
    assert rights["Keepers"] == ["settings:read", "settings:update", "updates:apply"]
    assert rights["Viewers"] == ["settings:read"]
    assert not rights["Nobody"]
    assert session.expires_at - session.created_at > timedelta(0)
