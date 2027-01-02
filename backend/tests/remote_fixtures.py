"""A request from afar in a test: what the entrance marks, without a second listener."""

from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient

from backend.app.core.auth_lifetime import VerifiedOutcome, capture_account, stage_session
from backend.app.core.remote_arrival import arriving_from_afar
from backend.app.services.remote_access import rules

FARM = "https://abcdefghij.bamdude.farm"


class FromAfar:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        with arriving_from_afar():
            await self.app(scope, receive, send)


@pytest.fixture
def remote_rules(monkeypatch):
    """This test's own list, as by default and without an end."""
    current = rules.RemoteRules()
    monkeypatch.setattr(rules, "current", current)
    current.take({}, None, None)
    return current


@asynccontextmanager
async def client_from_afar(token: str | None = None):
    from backend.app.main import app

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with AsyncClient(transport=ASGITransport(app=FromAfar(app)), base_url=FARM, headers=headers) as client:
        yield client


async def sign_in(db, user, *, remote: bool, issue_refresh=False):
    """A session of ``user`` on that side."""
    issued = await stage_session(
        db,
        VerifiedOutcome(capture_account(user), user.auth_source),
        remember_me=False,
        issue_refresh=issue_refresh,
        remote=remote,
    )
    await db.commit()
    return issued
