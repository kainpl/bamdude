"""GET /bug-report/reports — the read surface of the local bug_reports trail."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from backend.app.api.routes import bug_report as bug_report_routes
from backend.app.models.bug_report import BugReport


@pytest.fixture(autouse=True)
def _fresh_status_sync():
    bug_report_routes._reset_status_sync()
    yield
    bug_report_routes._reset_status_sync()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reports_come_back_newest_first_with_the_sync_flag(async_client: AsyncClient, db_session):
    db_session.add(
        BugReport(description="first", status="submitted", github_issue_number=1, github_issue_url="https://x/1")
    )
    db_session.add(BugReport(description="second", status="failed"))
    await db_session.commit()

    with patch("backend.app.api.routes.bug_report.sync_report_statuses", new=AsyncMock(return_value=False)) as sync:
        resp = await async_client.get("/api/v1/bug-report/reports")

    assert resp.status_code == 200
    body = resp.json()
    assert body["synced"] is False
    assert [r["description"] for r in body["reports"]] == ["second", "first"]
    assert body["reports"][1]["github_issue_url"] == "https://x/1"
    sync.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_long_description_is_trimmed_for_the_list(async_client: AsyncClient, db_session):
    db_session.add(BugReport(description="x" * 500, status="submitted"))
    await db_session.commit()

    with patch("backend.app.api.routes.bug_report.sync_report_statuses", new=AsyncMock(return_value=True)):
        resp = await async_client.get("/api/v1/bug-report/reports")

    assert resp.json()["synced"] is True
    assert len(resp.json()["reports"][0]["description"]) == 201


@pytest.mark.asyncio
@pytest.mark.integration
async def test_the_relay_is_asked_at_most_once_a_minute(async_client: AsyncClient, monkeypatch):
    """«My reports» polls every 5 s while a pack is in flight; each relay status call asks GitHub per issue."""
    clock = [1000.0]
    # The route's own clock only. ``bug_report_routes.time`` IS the time module: patching its ``monotonic``
    # froze the event loop's clock too, through this test's teardown (monkeypatch is undone last), so a
    # teardown wait never came due and pytest-timeout killed the xdist worker (0.7.5 CI, twice).
    monkeypatch.setattr(bug_report_routes, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    assert time.monotonic() != clock[0]  # the loop's clock still runs
    with patch("backend.app.api.routes.bug_report.sync_report_statuses", new=AsyncMock(return_value=True)) as sync:
        first = await async_client.get("/api/v1/bug-report/reports")
        clock[0] += 5
        second = await async_client.get("/api/v1/bug-report/reports")
        assert sync.await_count == 1
        assert first.json()["synced"] is True
        assert second.json()["synced"] is True
        clock[0] += 60
        await async_client.get("/api/v1/bug-report/reports")
        assert sync.await_count == 2
