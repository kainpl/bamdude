"""While a base profile is downloaded from GitHub, everybody else can write to the database.

SQLite has one writer. A profile cached on the session of whoever asked for it kept that lock until their
commit – across every later download, up to a minute – and the printers' own writes failed with «database is
locked». Here each session has a connection of its own, as in production, and every request to GitHub first
tries to begin a write from another one.
"""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from collections import Counter
from datetime import datetime

import pytest
from sqlalchemy import select

from backend.app.api.routes.local_presets import update_local_preset
from backend.app.core import database
from backend.app.models.local_preset import LocalPreset
from backend.app.models.orca_base_cache import OrcaBaseProfile
from backend.app.schemas.local_preset import LocalPresetUpdate
from backend.app.schemas.slicer import PresetRef
from backend.app.services import orca_profiles
from backend.app.services.assembly.presets import flatten
from backend.app.services.filament_authoring import create_family
from backend.tests.unit.services.test_orca_profiles_base_lookup import _GitHub, _manifest

pytestmark = pytest.mark.asyncio

#: A child, its parent and three templates: one named by each level and one that has a parent of its own.
PROFILES = {
    "Common": {"a": ["1"], "b": ["1"], "c": ["1"], "d": ["1"]},
    "Base": {"inherits": "Common", "include": ["Template 1"], "b": ["2"]},
    "Other base": {"a": ["9"]},
    "Template 1": {"inherits": "Template common", "c": ["3"]},
    "Template common": {"e": ["5"]},
    "Template 2": {"d": ["4"]},
}
WHOLE = {"a": ["1"], "b": ["2"], "c": ["3"], "d": ["4"], "e": ["5"]}


@pytest.fixture
def database_file(tmp_path):
    return tmp_path / "farm.db"


@pytest.fixture
def database_url(database_file) -> str:
    return f"sqlite+aiosqlite:///{database_file.as_posix()}"


class _WatchedGitHub(_GitHub):
    """GitHub that notes every request during which nobody else could have written."""

    def __init__(self, files: dict[str, dict], database_file):
        listed = [(name, f"filament/{name}.json") for name in files]
        super().__init__(
            {f"filament/{name}.json": {"name": name, **files[name]} for name in files}, _manifest(filament_list=listed)
        )
        self.database_file, self.blocked, self.silent = database_file, [], False

    def client(self):
        github, plain = self, super().client()

        class _Client(plain):
            async def get(self, url):
                other = sqlite3.connect(github.database_file, timeout=0, isolation_level=None)
                try:
                    other.execute("BEGIN IMMEDIATE")
                    other.execute("ROLLBACK")
                except sqlite3.OperationalError:
                    github.blocked.append(str(url).rpartition("/")[2])
                finally:
                    other.close()
                if github.silent:
                    github.asked.append(str(url))
                    raise orca_profiles.httpx.ConnectError("no network")
                return await super().get(url)

        return _Client


@pytest.fixture
def github(monkeypatch, database_file):
    orca_profiles.forget_vendor_manifest()
    fake = _WatchedGitHub(PROFILES, database_file)
    monkeypatch.setattr(orca_profiles.httpx, "AsyncClient", fake.client())
    yield fake
    orca_profiles.forget_vendor_manifest()


async def _preset(db, **setting) -> LocalPreset:
    row = LocalPreset(name="Mine", preset_type="filament", source="orcaslicer", setting=json.dumps(setting))
    db.add(row)
    await db.commit()
    return row


async def _cached(db) -> set[str]:
    return set(await db.scalars(select(OrcaBaseProfile.name)))


async def test_a_project_is_assembled(db_session, github):
    row = await _preset(db_session, name="Mine", inherits="Base", include=["Template 2"])
    preset = await flatten(
        db_session, None, PresetRef(source="local", id=str(row.id)), "filament", credential_snapshots=[]
    )
    assert {key: preset.flat[key] for key in WHOLE} == WHOLE
    assert github.blocked == []
    assert await _cached(db_session) == set(PROFILES) - {"Other base"}


async def test_an_archive_of_presets_is_imported(db_session, github):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        for name, base in (("One", "Other base"), ("Two", "Base"), ("Two", "Base"), ("Three", "Gone")):
            entry = f"filament/{name} {len(zf.namelist())}.json"
            zf.writestr(entry, json.dumps({"name": name, "type": "filament", "inherits": base}))
        zf.writestr("filament/broken.json", "{")
    out = await orca_profiles.import_orca_file("presets.zip", archive.getvalue(), db_session)
    await db_session.commit()
    assert (out["imported"], out["skipped"], out["errors"]) == (3, 1, ["filament/broken.json: Invalid JSON"])
    assert github.blocked == []
    stored = {row.name: json.loads(row.setting) for row in await db_session.scalars(select(LocalPreset))}
    assert (stored["One"]["a"], stored["Two"]["c"], stored["Three"]["inherits"]) == (["9"], ["3"], "Gone")


async def test_a_file_imported_twice_at_once_is_stored_once(db_session, github, monkeypatch):
    """While the first import waits for GitHub, a second one of the same file is over."""
    content = json.dumps({"name": "Mine", "type": "filament", "inherits": "Base"}).encode()
    resolve, outs = orca_profiles.resolve_preset, []

    async def resolve_slowly(*args, **kwargs):
        if not outs:
            outs.append(None)
            async with database.async_session() as other:
                outs.append(await orca_profiles.import_orca_file("mine.json", content, other))
                await other.commit()
        return await resolve(*args, **kwargs)

    monkeypatch.setattr(orca_profiles, "resolve_preset", resolve_slowly)
    first = await orca_profiles.import_orca_file("mine.json", content, db_session)
    await db_session.commit()
    assert [(out["imported"], out["skipped"], out["errors"]) for out in (outs[1], first)] == [(1, 0, []), (0, 1, [])]
    assert len((await db_session.scalars(select(LocalPreset))).all()) == 1


async def test_a_preset_is_edited(db_session, github):
    row = await _preset(db_session, name="Mine")
    said = LocalPresetUpdate(name="Renamed", setting={"inherits": "Base", "a": ["7"]})
    await update_local_preset(row.id, said, None, db_session)
    await db_session.commit()
    assert row.name == "Renamed" and json.loads(row.setting)["a"] == ["7"] and json.loads(row.setting)["e"] == ["5"]
    assert github.blocked == []


async def _filaments_of(db, **setting) -> list[dict | str]:
    """What a filament made of this preset for two printers is stored as; else why it is not."""
    row = await _preset(db, **setting)
    made = await create_family(
        db,
        vendor="Poly",
        filament_type="PETG",
        serial="Basic",
        printer_ids=[],
        printer_names=["Bambu Lab P1S 0.4 nozzle", "Bambu Lab A1 0.4 nozzle"],
        source_mode="preset",
        source="local",
        source_id=str(row.id),
    )
    return [root.error or json.loads((await db.get(LocalPreset, root.local_preset_id)).setting) for root in made.roots]


async def test_a_filament_is_made_of_a_preset(db_session, github):
    made = await _filaments_of(db_session, name="Mine", inherits="Base", include=["Template 2"])
    assert [{key: one[key] for key in WHOLE} for one in made] == [WHOLE, WHOLE]
    assert github.blocked == []


async def test_a_filament_is_made_of_a_preset_without_a_parent(db_session, github):
    made = await _filaments_of(db_session, name="Mine", include=["Template 2"], a=["7"])
    assert [(one["a"], one["d"], "include" in one) for one in made] == [(["7"], ["4"], False)] * 2


async def test_without_the_internet_a_filament_needs_only_the_parent_of_its_preset(db_session, github):
    """What lies deeper and is not here is left out, as before: a farm offline goes on making filaments."""
    db_session.add(
        OrcaBaseProfile(
            name="Base",
            profile_type="filament",
            setting=json.dumps({"inherits": "Common", "include": ["Template 1"], "b": ["2"]}),
        )
    )
    await db_session.commit()
    github.silent = True
    made = await _filaments_of(db_session, name="Mine", inherits="Base", a=["7"])
    assert [(one["a"], one["b"], one.get("inherits") or "") for one in made] == [(["7"], ["2"], "")] * 2


async def test_a_filament_is_not_made_of_a_preset_whose_parent_nobody_has(db_session, github):
    made = await _filaments_of(db_session, name="Mine", inherits="Gone", a=["7"])
    assert made == ["source preset content unavailable"] * 2


async def test_the_cache_is_refreshed(db_session, github):
    for name in ("Common", "Base", "Taken off"):
        db_session.add(OrcaBaseProfile(name=name, profile_type="filament", setting=json.dumps({"old": name})))
    await db_session.commit()
    assert await orca_profiles.refresh_base_cache(db_session) == {"refreshed": 2, "failed": 1, "total": 3}
    assert github.blocked == []
    kept = await db_session.execute(select(OrcaBaseProfile.name, OrcaBaseProfile.setting))
    assert {name: "old" in json.loads(setting) for name, setting in kept} == {
        "Common": False,
        "Base": False,
        "Taken off": True,
    }


async def test_a_refresh_without_the_internet_says_so_and_loses_nothing(db_session, github):
    db_session.add(OrcaBaseProfile(name="Common", profile_type="filament", setting=json.dumps({"old": 1})))
    await db_session.commit()
    fetched_at = await db_session.scalar(select(OrcaBaseProfile.fetched_at))
    github.silent = True
    assert await orca_profiles.refresh_base_cache(db_session) == {"refreshed": 0, "failed": 1, "total": 1}
    row = await db_session.scalar(select(OrcaBaseProfile).execution_options(populate_existing=True))
    assert json.loads(row.setting) == {"old": 1} and row.fetched_at == fetched_at


async def test_without_the_internet_nobody_waits_for_one_profile_twice(db_session, github):
    """Each request there ends by its time limit; an old copy is used, and what has none is missing."""
    long_ago = datetime(2020, 1, 1)
    db_session.add(
        OrcaBaseProfile(
            name="Base",
            profile_type="filament",
            setting=json.dumps({"include": ["Template 1"], "b": ["2"]}),
            fetched_at=long_ago,
        )
    )
    row = await _preset(db_session, name="Mine")
    github.silent = True
    await update_local_preset(row.id, LocalPresetUpdate(setting={"inherits": "Base", "a": ["7"]}), None, db_session)
    await db_session.commit()
    assert json.loads(row.setting) == {"inherits": "Base", "a": ["7"], "b": ["2"]}
    asked = Counter(url.rpartition("/")[2] for url in github.asked)
    assert (asked["Base.json"], asked["Template 1.json"]) == (1, 1)
    assert github.blocked == []


async def test_a_profile_another_request_cached_meanwhile_is_read_from_the_cache(db_session, github, monkeypatch):
    """Two requests may download one parent at once; the loser's refused insert is nobody's error."""
    row = await _preset(db_session, name="Mine", inherits="Base", include=["Template 2"])
    cache, lost = orca_profiles._cache_base_profile, []

    async def cache_after_another(name, profile_type, data, db):
        if name not in lost:
            lost.append(name)
            async with database.async_session() as other:
                await cache(name, profile_type, data, other)
                await other.commit()
            db.add(OrcaBaseProfile(name=name, profile_type=profile_type, setting=json.dumps(data)))
            return
        await cache(name, profile_type, data, db)

    monkeypatch.setattr(orca_profiles, "_cache_base_profile", cache_after_another)
    preset = await flatten(
        db_session, None, PresetRef(source="local", id=str(row.id)), "filament", credential_snapshots=[]
    )
    assert {key: preset.flat[key] for key in WHOLE} == WHOLE
    assert set(lost) == set(PROFILES) - {"Other base"} and github.blocked == []
