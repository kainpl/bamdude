"""An edited Bambu Cloud preset keeps what refers to it (upstream #3930).

Bambu Cloud has no update call: an edit deletes the preset and saves a copy
under a new id. What BamDude stored under the old id (a slicing pipeline's
Bambu Cloud refs, a spool's slicer preset, the cloud copy a local preset was
pushed to) moves to the new id; a copy Bambu refuses brings the old preset back,
under yet another id, which the references then follow; the Slice dialog's
cached cloud list is dropped on every create, edit and delete.

Bambu Cloud is replaced below the HTTP client (``httpx.MockTransport``); the
route, the service and the follow-up run as shipped.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select

from backend.app.api.routes import slicer_presets
from backend.app.models.local_preset import LocalPreset
from backend.app.models.slicer_pipeline import SlicerPipeline
from backend.app.models.spool import Spool
from backend.app.models.user import User
from backend.app.models.user_filament import UserFilamentPreset
from backend.app.services import bambu_cloud, cloud_credentials, cloud_preset_refs
from backend.app.services.filament_push import push_family

pytestmark = pytest.mark.asyncio

SETTINGS = "/v1/iot-service/api/slicer/setting"
OLD, NEW, BACK = "PFUS0ld0001", "PFUSnew0002", "PFUSbak0003"
ORIGINAL = {"filament_settings_id": '"Mine"', "nozzle_temperature": ["220"]}
DETAIL = {
    "setting_id": OLD,
    "name": "Mine",
    "type": "filament",
    "base_id": "GFSA00",
    "version": "2.0.0.1",
    "setting": ORIGINAL,
}


class FakeBambu:
    """Answers by ``(METHOD, path)``; a list is consumed one per call (the last one repeats)."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.posted: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path)
        if key not in self.answers:
            raise AssertionError(f"unexpected request to Bambu: {key}")
        if request.method == "POST":
            self.posted.append(json.loads(request.content))
        answer = self.answers[key]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        return httpx.Response(answer[0], json=answer[1])


@pytest.fixture
def bambu(monkeypatch):
    def install(answers: dict) -> FakeBambu:
        fake = FakeBambu(answers)
        monkeypatch.setattr(bambu_cloud, "_shared_http_client", httpx.AsyncClient(transport=httpx.MockTransport(fake)))
        bambu_cloud.invalidate_validation_cache()
        return fake

    yield install
    bambu_cloud.invalidate_validation_cache()


def _edit(post) -> dict:
    return {
        ("GET", f"{SETTINGS}/{OLD}"): (200, DETAIL),
        ("DELETE", f"{SETTINGS}/{OLD}"): (200, {}),
        ("POST", SETTINGS): post,
    }


async def _sign_in(db_session) -> None:
    admin = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    admin.cloud_token, admin.cloud_refresh_token = "acc", "ref"
    admin.cloud_email, admin.cloud_region = "me@example.com", "global"
    await db_session.commit()


async def _references(db_session) -> tuple[int, int, int]:
    pipeline = SlicerPipeline(
        name="PETG fast",
        printer_preset_source="cloud",
        printer_preset_id=OLD,
        # A local preset that happens to carry the same id string is another preset.
        process_preset_source="local",
        process_preset_id=OLD,
        filament_presets_json=json.dumps([{"source": "cloud", "id": OLD}, {"source": "local", "id": OLD}]),
    )
    spool = Spool(material="PETG", slicer_filament=OLD, slicer_filament_name="Mine")
    pushed = UserFilamentPreset(ecosystem="bambu", source="local", name="Mine", pushed_cloud_id=OLD)
    db_session.add_all([pipeline, spool, pushed])
    await db_session.commit()
    return pipeline.id, spool.id, pushed.id


async def _read(db_session, ids) -> tuple[SlicerPipeline, Spool, UserFilamentPreset]:
    db_session.expire_all()
    pipeline_id, spool_id, pushed_id = ids
    return (
        await db_session.get(SlicerPipeline, pipeline_id),
        await db_session.get(Spool, spool_id),
        await db_session.get(UserFilamentPreset, pushed_id),
    )


async def test_an_edit_moves_what_named_the_old_id(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(_edit((200, {"setting_id": NEW})))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["setting_id"] == NEW
    pipeline, spool, pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == NEW
    assert pipeline.process_preset_id == OLD  # the local one stays
    assert json.loads(pipeline.filament_presets_json) == [
        {"source": "cloud", "id": NEW},
        {"source": "local", "id": OLD},
    ]
    assert (spool.slicer_filament, spool.slicer_filament_name) == (NEW, "Mine 2")
    assert pushed.pushed_cloud_id == NEW


async def test_a_refused_copy_restores_the_old_preset_and_the_references_follow_it(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit([(400, {"message": "The name is taken"}), (200, {"setting_id": BACK})]))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "Failed to update setting: The name is taken. The previous version was restored."
    # The second POST is the old preset as it was read before the delete.
    restored = fake.posted[1]
    assert (restored["name"], restored["base_id"], restored["version"]) == ("Mine", "GFSA00", "2.0.0.1")
    assert restored["setting"] == ORIGINAL
    pipeline, spool, pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == BACK
    assert json.loads(pipeline.filament_presets_json)[0] == {"source": "cloud", "id": BACK}
    assert (spool.slicer_filament, spool.slicer_filament_name) == (BACK, "Mine")
    assert pushed.pushed_cloud_id == BACK


async def test_when_the_restore_is_refused_too_nothing_moves(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(_edit((400, {"message": "The name is taken"})))

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"].endswith("The previous version could not be restored.")
    pipeline, spool, pushed = await _read(db_session, ids)
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (OLD, OLD, OLD)


@pytest.mark.parametrize(
    ("method", "path", "body", "answers"),
    [
        (
            "POST",
            "/api/v1/cloud/settings",
            {"type": "filament", "name": "Mine", "base_id": "GFSA00", "setting": {}},
            {("POST", SETTINGS): (200, {"setting_id": NEW})},
        ),
        ("PUT", f"/api/v1/cloud/settings/{OLD}", {"name": "Mine 2", "setting": {}}, _edit((200, {"setting_id": NEW}))),
        ("PUT", f"/api/v1/cloud/settings/{OLD}", {"name": "Mine 2", "setting": {}}, _edit((400, {"message": "no"}))),
        ("DELETE", f"/api/v1/cloud/settings/{OLD}", None, {("DELETE", f"{SETTINGS}/{OLD}"): (200, {})}),
    ],
    ids=["create", "edit", "refused-edit", "delete"],
)
async def test_the_cached_cloud_list_is_dropped(async_client, db_session, bambu, method, path, body, answers):
    await _sign_in(db_session)
    bambu(answers)
    slicer_presets._cloud_cache[(0, "stale")] = (0.0, None)  # type: ignore[assignment]

    await async_client.request(method, path, json=body)

    assert slicer_presets._cloud_cache == {}


# ---------------------------------------------------------------------------
# The push of a local preset is the other door that edits a cloud copy.
# ---------------------------------------------------------------------------


async def _pushed_family(db_session):
    cloud_credentials.open_admission()
    owner = User(username="push-owner", role="admin", is_active=True)
    db_session.add(owner)
    await db_session.commit()
    captured = await cloud_credentials.snapshot(db_session, owner, "bambu")
    await db_session.commit()
    preset = LocalPreset(
        name="Mine",
        preset_type="filament",
        source="authored",
        setting=json.dumps({"name": "Mine", "filament_id": "Pabc1234"}),
    )
    db_session.add(preset)
    await db_session.flush()
    row = UserFilamentPreset(
        owner_user_id=None,
        bambu_pushed_owner_identity=owner.account_identity,
        ecosystem="bambu",
        source="local",
        local_preset_id=preset.id,
        name="Mine",
        family_filament_id="Pabc1234",
        pushed_cloud_id=OLD,
        push_dirty=True,
    )
    pipeline = SlicerPipeline(
        name="PETG fast",
        printer_preset_source="cloud",
        printer_preset_id="PFUSprinter",
        process_preset_source="cloud",
        process_preset_id="PFUSprocess",
        filament_presets_json=json.dumps([{"source": "cloud", "id": OLD}]),
    )
    db_session.add_all([row, pipeline])
    await db_session.commit()
    cloud = AsyncMock()
    cloud.credential_snapshot = captured
    cloud.is_authenticated = True
    return cloud, row.id, pipeline.id


async def test_a_push_that_renumbers_its_copy_takes_the_references_along(db_session):
    cloud, row_id, pipeline_id = await _pushed_family(db_session)
    cloud.update_setting.return_value = {"setting_id": NEW, "name": "Mine"}

    with patch("backend.app.services.filament_push._build_bambu_cloud", new=AsyncMock(return_value=cloud)):
        results = await push_family(db_session, filament_id="Pabc1234")

    assert results[0]["status"] == "updated"
    db_session.expire_all()
    assert (await db_session.get(UserFilamentPreset, row_id)).pushed_cloud_id == NEW
    pipeline = await db_session.get(SlicerPipeline, pipeline_id)
    assert json.loads(pipeline.filament_presets_json) == [{"source": "cloud", "id": NEW}]


@pytest.mark.parametrize("restored", [BACK, None], ids=["restored", "lost"])
async def test_a_refused_push_keeps_the_copy_it_has(db_session, restored):
    cloud, row_id, pipeline_id = await _pushed_family(db_session)
    cloud.update_setting.side_effect = bambu_cloud.BambuCloudUpdateFailed("refused", restored_setting_id=restored)

    with patch("backend.app.services.filament_push._build_bambu_cloud", new=AsyncMock(return_value=cloud)):
        results = await push_family(db_session, filament_id="Pabc1234")

    assert results[0]["status"] == "error"
    db_session.expire_all()
    row = await db_session.get(UserFilamentPreset, row_id)
    # The copy that exists now is the one the row names; a lost copy is pushed anew next time.
    assert (row.pushed_cloud_id, row.push_dirty) == (restored, True)
    pipeline = await db_session.get(SlicerPipeline, pipeline_id)
    assert json.loads(pipeline.filament_presets_json) == [{"source": "cloud", "id": restored or OLD}]


# ---------------------------------------------------------------------------
# Spoolman keeps a spool's preset in its extra fields.
# ---------------------------------------------------------------------------


class _Source:
    enabled, url, generation = True, "http://spoolman.lan:7912", 7


async def test_spoolman_spools_of_the_old_id_move(db_session, monkeypatch):
    from backend.app.api.routes import spoolman_inventory
    from backend.app.services import spoolman_source, spoolman_source_changes

    client = AsyncMock()
    client.get_all_spools.return_value = [
        {"id": 1, "extra": {"bambu_slicer_filament": json.dumps(OLD)}},
        {"id": 2, "extra": {"bambu_slicer_filament": json.dumps("GFL99")}},
        {"id": 3, "extra": {}},
    ]
    monkeypatch.setattr(spoolman_source_changes, "settled_snapshot", AsyncMock(return_value=_Source()))
    monkeypatch.setattr(spoolman_source, "generation", lambda: 7)
    monkeypatch.setattr(spoolman_inventory, "_client_for", AsyncMock(return_value=client))

    await cloud_preset_refs.follow(db_session, OLD, NEW, "Mine 2")

    client.get_all_spools.assert_awaited_once_with(allow_archived=True)
    client.merge_spool_extra.assert_awaited_once_with(
        1, {"bambu_slicer_filament": json.dumps(NEW), "bambu_slicer_filament_name": json.dumps("Mine 2")}
    )


async def test_spoolman_off_is_not_asked(db_session, monkeypatch):
    from backend.app.api.routes import spoolman_inventory
    from backend.app.services import spoolman_source_changes

    off = _Source()
    off.enabled = False
    client_for = AsyncMock()
    monkeypatch.setattr(spoolman_source_changes, "settled_snapshot", AsyncMock(return_value=off))
    monkeypatch.setattr(spoolman_inventory, "_client_for", client_for)

    await cloud_preset_refs.follow(db_session, OLD, NEW, None)

    client_for.assert_not_awaited()
