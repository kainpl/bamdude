"""Choosing where a slicer runs: the settings, what follows them, and what the pages are told."""

import json
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.api.routes import support
from backend.app.api.routes.settings import get_setting, set_setting
from backend.app.models.group import Group
from backend.app.models.user import User
from backend.app.services.local_slicer.bundle import verified_bundle
from backend.app.services.local_slicer.runtime import local_slicers
from backend.app.services.slicer_api import REQUIRED_SIDECAR_VERSION
from backend.tests.auth_helpers import mint_test_access

pytestmark = pytest.mark.asyncio

FOLDER = "C:\\Program Files\\OrcaSlicer"


@pytest.fixture
def slicers(monkeypatch):
    """The runtime without processes: what it was told to run, and what it says."""

    class Told:
        wanted: list[set] = []
        rescans = 0
        state = "ready"

    Told.wanted = []

    async def status(kind):
        return {
            "state": Told.state,
            "reason": "offline" if Told.state == "presets_failed" else None,
            "version": "2.5.5",
            "path": FOLDER,
            "checked_version": "2.5.4",
            "downloaded_bytes": None,
            "restarts": 2,
            "sidecar_version": "1.10.0",
            "sidecar_node_version": "26.15.1",
            "sidecar_commit": "f" * 40,
        }

    async def rescan():
        Told.rescans += 1

    monkeypatch.setattr(local_slicers, "apply", lambda wanted: Told.wanted.append(set(wanted)))
    monkeypatch.setattr(local_slicers, "status", status)
    monkeypatch.setattr(local_slicers, "rescan", rescan)
    return Told


async def test_the_choice_is_followed_at_once(async_client, db_session, slicers):
    defaults = (await async_client.get("/api/v1/settings/")).json()
    assert defaults["slicer_source_orcaslicer"] == defaults["slicer_source_bambu_studio"] == "sidecar"

    chosen = {"use_slicer_api": True, "slicer_source_orcaslicer": "installed"}
    saved = await async_client.put("/api/v1/settings/", json=chosen)
    assert saved.status_code == 200, saved.text
    assert saved.json()["slicer_source_orcaslicer"] == "installed"
    await async_client.put("/api/v1/settings/", json={"slicer_source_bambu_studio": "installed"})
    await async_client.put("/api/v1/settings/", json={"currency": "EUR"})
    await async_client.put("/api/v1/settings/", json={"slicer_source_orcaslicer": "sidecar"})
    await async_client.put("/api/v1/settings/", json={"use_slicer_api": False})
    assert slicers.wanted == [{"orcaslicer"}, {"orcaslicer", "bambu_studio"}, {"bambu_studio"}, set()]


async def test_a_reset_gives_them_up(async_client, db_session, slicers):
    await async_client.put("/api/v1/settings/", json={"use_slicer_api": True, "slicer_source_orcaslicer": "installed"})
    assert (await async_client.post("/api/v1/settings/reset")).json()["slicer_source_orcaslicer"] == "sidecar"
    assert slicers.wanted[-1] == set()


@pytest.mark.parametrize("value", [None, "cloud", "C:\\Users\\Public\\slicer.exe"])
async def test_only_the_two_sources_are_stored(async_client, db_session, slicers, value):
    refused = await async_client.put("/api/v1/settings/", json={"slicer_source_orcaslicer": value})
    assert refused.status_code == 422
    assert await get_setting(db_session, "slicer_source_orcaslicer") is None
    assert slicers.wanted == []


async def test_only_an_administrator_chooses_and_sees_the_folder(async_client, db_session, slicers):
    group = Group(name="Settings", permissions=["settings:read", "settings:update", "library:read"])
    user = User(username="operator", password_hash="x", is_active=True, groups=[group])
    db_session.add(user)
    await db_session.commit()
    mine = {"Authorization": f"Bearer {await mint_test_access(db_session, user=user)}"}
    changed = await async_client.put("/api/v1/settings/", json={"slicer_source_orcaslicer": "installed"}, headers=mine)
    assert changed.status_code == 403
    assert (await async_client.get("/api/v1/slicer/sources", headers=mine)).status_code == 403
    assert (await async_client.post("/api/v1/slicer/sources/rescan", headers=mine)).status_code == 403
    assert (slicers.wanted, slicers.rescans) == ([], 0)

    await set_setting(db_session, "use_slicer_api", "true")
    await set_setting(db_session, "slicer_source_orcaslicer", "installed")
    await db_session.commit()
    health = await async_client.get("/api/v1/slicer/health/orcaslicer", headers=mine)
    assert health.status_code == 200
    assert "Program Files" not in health.text

    sources = (await async_client.get("/api/v1/slicer/sources")).json()
    assert sources["orcaslicer"]["source"] == "installed"
    assert sources["bambu_studio"]["source"] == "sidecar"
    assert sources["orcaslicer"]["installed"]["path"] == FOLDER
    rescanned = await async_client.post("/api/v1/slicer/sources/rescan")
    assert rescanned.json() == sources
    assert slicers.rescans == 1


async def test_health_of_an_installed_slicer(async_client, db_session, slicers):
    await set_setting(db_session, "use_slicer_api", "true")
    await set_setting(db_session, "slicer_source_orcaslicer", "installed")
    await db_session.commit()
    health = (await async_client.get("/api/v1/slicer/health/orcaslicer")).json()
    assert health == {
        "healthy": True,
        "source": "installed",
        "url": None,
        "state": "ready",
        "reason": None,
        "version": "2.5.5",
        "checked_version": "2.5.4",
        "downloaded_bytes": None,
        "restarts": 2,
        "sidecar_version": "1.10.0",
        "sidecar_node_version": "26.15.1",
        "sidecar_commit": "f" * 40,
    }
    slicers.state = "presets_failed"
    health = (await async_client.get("/api/v1/slicer/health/orcaslicer")).json()
    assert (health["healthy"], health["state"], health["reason"]) == (False, "presets_failed", "offline")
    assert "could not be downloaded" in health["error"]
    uk = {"X-BamDude-Language": "uk"}
    health = (await async_client.get("/api/v1/slicer/health/orcaslicer", headers=uk)).json()
    assert "OrcaSlicer" in health["error"]
    assert "could not" not in health["error"]


async def test_the_support_pack_says_all_but_the_folder(test_engine, db_session, slicers, monkeypatch):
    sessions = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(support, "async_session", sessions)
    asked = []

    async def fetch(url, timeout=2.0):
        asked.append(url)
        return {
            "reachable": True,
            "version": "02.09.02.65",
            "sidecar_version": "1.7.0",
            "sidecar_node_version": None,
            "sidecar_commit": None,
        }

    monkeypatch.setattr(support, "_fetch_slicer_health", fetch)
    await set_setting(db_session, "slicer_source_orcaslicer", "installed")
    await set_setting(db_session, "bambu_studio_api_url", "http://bambu:3001")
    await db_session.commit()
    info = await support._collect_slicer_api_info()
    assert asked == ["http://bambu:3001"]
    assert (info["orcaslicer_source"], info["bambu_studio_source"]) == ("installed", "sidecar")
    assert (info["orcaslicer_state"], info["orcaslicer_version"], info["orcaslicer_restarts"]) == ("ready", "2.5.5", 2)
    assert info["bambu_studio_version"] == "02.09.02.65"
    # How old the sidecar's image is, beside what this BamDude needs (1.10.0 is the service it ships).
    assert info["bambu_studio_sidecar_version"] == "1.7.0"
    assert info["bambu_studio_sidecar_commit"] is None
    assert info["sidecar_required"] == str(REQUIRED_SIDECAR_VERSION)
    assert info["orcaslicer_sidecar_version"] == "1.10.0"
    assert info["orcaslicer_sidecar_node_version"] == "26.15.1"
    assert info["service_version"] == str(verified_bundle().sidecar_version)
    json.dumps(info)
    assert str(Path(FOLDER)) not in str(info)
