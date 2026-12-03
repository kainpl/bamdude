"""Settings shows BamDude's licence and the installation's third-party notices from where the distribution put them.

The Docker image keeps them in /app (the application directory), the Windows installer at the install root above
{app}\\app; a checkout has no notices, and the route says so with a code the frontend reacts to."""

import os

import pytest
from httpx import AsyncClient

from backend.app.core.config import settings


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    app = tmp_path / "install" / "app"
    app.mkdir(parents=True)
    monkeypatch.setattr(settings, "app_dir", app)
    return app


@pytest.mark.asyncio
async def test_the_notices_beside_the_application_are_shown(async_client: AsyncClient, app_dir):
    (app_dir / "THIRD_PARTY_NOTICES.txt").write_text("FFmpeg 8.1.4\nLicence: GPL", encoding="utf-8")
    (app_dir / "LICENSE").write_text("GNU AFFERO GENERAL PUBLIC LICENSE", encoding="utf-8")

    notices = await async_client.get("/api/v1/about/licenses/third-party")
    licence = await async_client.get("/api/v1/about/licenses/license")

    assert notices.status_code == 200
    assert notices.json() == {"name": "THIRD_PARTY_NOTICES.txt", "text": "FFmpeg 8.1.4\nLicence: GPL"}
    assert licence.json()["text"] == "GNU AFFERO GENERAL PUBLIC LICENSE"


@pytest.mark.skipif(os.name != "nt", reason="the install root above {app}\\app is a Windows layout")
@pytest.mark.asyncio
async def test_the_windows_install_root_is_read(async_client: AsyncClient, app_dir):
    (app_dir.parent / "LICENSE.txt").write_text("AGPL", encoding="utf-8")
    response = await async_client.get("/api/v1/about/licenses/license")
    assert response.json() == {"name": "LICENSE.txt", "text": "AGPL"}


@pytest.mark.asyncio
async def test_an_installation_without_notices_says_so(async_client: AsyncClient, app_dir):
    response = await async_client.get("/api/v1/about/licenses/third-party")
    assert response.status_code == 404
    assert response.json()["detail"]["error"] == "notices_not_shipped"


@pytest.mark.asyncio
async def test_only_the_two_files_can_be_asked_for(async_client: AsyncClient, app_dir):
    (app_dir / "secret.txt").write_text("no", encoding="utf-8")
    assert (await async_client.get("/api/v1/about/licenses/secret.txt")).status_code == 422
    assert (await async_client.get("/api/v1/about/licenses/..%2Fsecret.txt")).status_code in (404, 422)
