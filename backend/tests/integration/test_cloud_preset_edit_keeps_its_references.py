"""An edited Bambu Cloud preset keeps what refers to it (upstream #3930).

BamDude saves an edit by deleting the preset and posting a copy, which gets a
new id. What BamDude stored under the old id (a slicing pipeline's Bambu Cloud
refs, a spool's slicer preset, the cloud copy a local preset was pushed to, an
open Flow Rate calibration's presets) moves to the new id; a copy Bambu refuses
brings the old preset back, under yet another id, which the references then
follow; a copy whose answer was lost is looked for in the list before anything
is posted again – as a preset the list before the edit did not have, never one
that held its name already – and a rename onto a name another preset holds is
refused before anything is deleted; the Slice dialog's cached cloud list is dropped on every
create, edit and delete, after the references moved; what could not be moved is
named in the answer.

Bambu Cloud is replaced below the HTTP client (``httpx.MockTransport``); the
route, the service and the follow-up run as shipped.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select

from backend.app.api.routes import cloud as cloud_routes, slicer_presets
from backend.app.models.calibration_session import CalibrationSession
from backend.app.models.local_preset import LocalPreset
from backend.app.models.slicer_pipeline import SlicerPipeline
from backend.app.models.spool import Spool
from backend.app.models.user import User
from backend.app.models.user_filament import UserFilamentPreset
from backend.app.services import bambu_cloud, cloud_credentials, cloud_preset_refs, filament_preset_sync
from backend.app.services.cloud_credentials import CredentialSnapshot
from backend.app.services.filament_push import push_blobs, push_family

pytestmark = pytest.mark.asyncio

SETTINGS = "/v1/iot-service/api/slicer/setting"
LISTING = ("GET", SETTINGS)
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
        self.asked: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path)
        self.asked.append(key)
        if key not in self.answers:
            raise AssertionError(f"unexpected request to Bambu: {key}")
        if request.method == "POST":
            self.posted.append(json.loads(request.content))
        answer = self.answers[key]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer[0], json=answer[1])


@pytest.fixture(autouse=True)
def _no_list_lag(monkeypatch):
    """A lost answer's copy is read from the list twice; the pause between is not waited here."""
    monkeypatch.setattr(bambu_cloud, "_LIST_LAG_SECONDS", 0)


@pytest.fixture
def bambu(monkeypatch):
    def install(answers: dict) -> FakeBambu:
        fake = FakeBambu(answers)
        monkeypatch.setattr(bambu_cloud, "_shared_http_client", httpx.AsyncClient(transport=httpx.MockTransport(fake)))
        bambu_cloud.invalidate_validation_cache()
        return fake

    yield install
    bambu_cloud.invalidate_validation_cache()


def _listing(*presets: tuple[str, str]) -> tuple[int, dict]:
    """Bambu's list of this account's own filament presets, ``(setting_id, name)`` each."""
    private = [{"setting_id": setting_id, "name": name} for setting_id, name in presets]
    return 200, {"filament": {"private": private, "public": []}, "printer": None, "print": None}


def _edit(post, *after, before=None) -> dict:
    """One edit of OLD: its detail, the list before the edit (OLD alone unless given), the delete,
    the copy's POST answer(s), and the list read after it (``after``, one answer per read)."""
    return {
        ("GET", f"{SETTINGS}/{OLD}"): (200, DETAIL),
        LISTING: [before or _listing((OLD, "Mine")), *after],
        ("DELETE", f"{SETTINGS}/{OLD}"): (200, {}),
        ("POST", SETTINGS): post,
    }


async def _sign_in(db_session) -> CredentialSnapshot:
    """Signs the test admin in to Bambu Cloud; the credential a lost preset's token is bound to."""
    admin = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    admin.cloud_token, admin.cloud_refresh_token = "acc", "ref"
    admin.cloud_email, admin.cloud_region = "me@example.com", "global"
    await db_session.commit()
    return await cloud_credentials.snapshot(db_session, admin, "bambu")


async def _sign_in_again(db_session) -> None:
    """The test admin signs in to Bambu Cloud again (another account): the credential's generation moves on."""
    admin = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    admin.cloud_token, admin.cloud_email = "other", "other@example.com"
    admin.bambu_cloud_generation += 1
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
    assert resp.json()["references_left_behind"] == []
    pipeline, spool, pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == NEW
    assert pipeline.process_preset_id == OLD  # the local one stays
    assert json.loads(pipeline.filament_presets_json) == [
        {"source": "cloud", "id": NEW},
        {"source": "local", "id": OLD},
    ]
    assert (spool.slicer_filament, spool.slicer_filament_name) == (NEW, "Mine 2")
    assert pushed.pushed_cloud_id == NEW


async def test_a_copy_answered_201_is_saved(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit((201, {"setting_id": NEW})))

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.status_code == 200, resp.text
    assert len(fake.posted) == 1  # nothing restored
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == NEW


async def test_a_refused_copy_restores_the_old_preset_and_the_references_follow_it(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit([(400, {"message": "The name is taken"}), (200, {"setting_id": BACK})]))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == {
        "error": "cloud_edit_refused",
        "message": "Failed to update setting: The name is taken. The previous version was restored.",
        "restored_setting_id": BACK,
        "lost_token": None,
        "references_left_behind": [],
    }
    # The second POST is the old preset as it was read before the delete, its values as strings.
    restored = fake.posted[1]
    assert (restored["name"], restored["base_id"], restored["version"]) == ("Mine", "GFSA00", "2.0.0.1")
    assert restored["setting"] == {**ORIGINAL, "nozzle_temperature": "220"}
    pipeline, spool, pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == BACK
    assert json.loads(pipeline.filament_presets_json)[0] == {"source": "cloud", "id": BACK}
    assert (spool.slicer_filament, spool.slicer_filament_name) == (BACK, "Mine")
    assert pushed.pushed_cloud_id == BACK


async def test_a_restore_whose_answer_was_lost_is_found_in_the_list(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(
        {
            **_edit([(400, {"message": "The name is taken"}), httpx.ReadTimeout("slow")], _listing((BACK, "Mine"))),
        }
    )

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"]["restored_setting_id"] == BACK
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == BACK


async def test_a_lost_restore_with_no_list_from_before_adopts_nothing(async_client, db_session, bambu):
    """The restore's answer is lost and nothing tells a new "Mine" from one that was there: none is taken."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(
        _edit(
            [(400, {"message": "The name is taken"}), httpx.ReadTimeout("slow")],
            _listing((BACK, "Mine")),
            before=(500, {}),
        )
    )

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"]["restored_setting_id"] is None
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == OLD


async def test_when_the_restore_is_refused_too_nothing_moves(async_client, db_session, bambu, monkeypatch):
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(_edit((400, {"message": "The name is taken"})))
    _spoolman(monkeypatch).get_all_spools.return_value = _on(OLD)

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.status_code == 502, resp.text
    detail = resp.json()["detail"]
    assert detail["message"].endswith("The previous version could not be restored.")
    assert (detail["error"], detail["restored_setting_id"]) == ("cloud_edit_refused", None)
    # Nothing to move them to: what still names the lost preset is named, so the person is told.
    assert detail["references_left_behind"] == ["database_lost", "spoolman_lost"]
    pipeline, spool, pushed = await _read(db_session, ids)
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (OLD, OLD, OLD)


async def test_a_lost_edit_hands_the_editor_a_token_for_its_own_preset(async_client, db_session, bambu):
    """The token proves this account lost OLD, a filament preset: of no other account or type."""
    credential = await _sign_in(db_session)
    bambu(_edit((400, {"message": "The name is taken"})))

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    token = resp.json()["detail"]["lost_token"]
    assert cloud_preset_refs.lost_setting_id(token, credential, "filament") == OLD
    assert cloud_preset_refs.lost_setting_id(token, credential, "print") is None
    another_account = replace(credential, account_identity="another-account")
    assert cloud_preset_refs.lost_setting_id(token, another_account, "filament") is None
    another_sign_in = replace(credential, generation=credential.generation + 1)
    assert cloud_preset_refs.lost_setting_id(token, another_sign_in, "filament") is None


async def test_a_restored_preset_carries_no_token(async_client, db_session, bambu):
    await _sign_in(db_session)
    bambu(_edit([(400, {"message": "The name is taken"}), (200, {"setting_id": BACK})]))

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.json()["detail"]["restored_setting_id"] == BACK
    assert resp.json()["detail"]["lost_token"] is None


async def test_a_lost_restore_is_found_on_the_second_read(async_client, db_session, bambu):
    """The restore's answer is lost and the first read still lags: the second names it."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(
        _edit(
            [(400, {"message": "The name is taken"}), httpx.ReadTimeout("slow")],
            _listing((OLD, "Mine")),
            _listing((BACK, "Mine")),
        )
    )

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.json()["detail"]["restored_setting_id"] == BACK
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == BACK


async def test_an_expired_sign_in_on_the_first_read_deletes_nothing(async_client, db_session, bambu, monkeypatch):
    """The list before the edit answers Bambu's expiry, and it cannot be renewed: nothing is deleted."""
    await _sign_in(db_session)
    fake = bambu(_edit((200, {"setting_id": NEW}), before=(401, {"code": 4, "error": "Please login.", "message": ""})))
    monkeypatch.setattr(cloud_routes, "_refresh_or_invalidate", AsyncMock(return_value="invalidated"))

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.status_code == 401, resp.text
    assert ("DELETE", f"{SETTINGS}/{OLD}") not in fake.asked
    assert fake.posted == []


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
    filament_preset_sync._sync_wakeup.clear()

    await async_client.request(method, path, json=body)

    assert slicer_presets._cloud_cache == {}
    assert filament_preset_sync._sync_wakeup.is_set()  # the mirrors are read again


async def test_a_copy_whose_answer_was_lost_is_found_in_the_list(async_client, db_session, bambu):
    """No verdict from Bambu: the copy may be stored. The list says it is, and nothing is posted again."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit(httpx.ReadTimeout("slow"), _listing(("GFL99", "Other"), (NEW, "Mine 2"))))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["setting_id"] == NEW
    assert len(fake.posted) == 1
    pipeline, spool, pushed = await _read(db_session, ids)
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (NEW, NEW, NEW)


async def test_a_lost_answer_whose_copy_is_not_listed_restores_the_old_preset(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit([httpx.ReadTimeout("slow"), (200, {"setting_id": BACK})], _listing()))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"]["restored_setting_id"] == BACK
    assert fake.posted[1]["name"] == "Mine"
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == BACK


@pytest.mark.parametrize(
    ("post", "listing", "ending"),
    [
        (httpx.ReadTimeout("slow"), (500, {}), "could not be confirmed – check the preset list."),
        ((200, {}), (500, {}), "Bambu Cloud did not say under which id it saved the edit – check the preset list."),
        # Two own presets under the edited name: neither is known to be this copy.
        (
            httpx.ReadTimeout("slow"),
            _listing((NEW, "Mine 2"), ("PFUSz", "Mine 2")),
            "could not be confirmed – check the preset list.",
        ),
    ],
    ids=["lost-answer", "no-id", "two-listed"],
)
async def test_an_edit_that_cannot_be_confirmed_posts_nothing_again(
    async_client, db_session, bambu, post, listing, ending
):
    """The list cannot say either: a second post could make a second preset, so none is made."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit(post, listing))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 502, resp.text
    detail = resp.json()["detail"]
    assert detail["message"].endswith(ending)
    assert (detail["error"], detail["restored_setting_id"]) == ("cloud_edit_refused", None)
    assert len(fake.posted) == 1
    pipeline, spool, pushed = await _read(db_session, ids)
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (OLD, OLD, OLD)


async def test_a_lost_answer_never_takes_a_preset_that_had_the_name(async_client, db_session, bambu):
    """With no list from before the edit, a listed "Mine 2" may be another preset: nothing is adopted."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit(httpx.ReadTimeout("slow"), _listing(("PFUSother9", "Mine 2")), before=(500, {})))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 502, resp.text
    detail = resp.json()["detail"]
    assert detail["message"].endswith("could not be confirmed – check the preset list.")
    assert detail["restored_setting_id"] is None
    assert len(fake.posted) == 1
    pipeline, spool, pushed = await _read(db_session, ids)
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (OLD, OLD, OLD)


async def test_a_lost_answer_takes_only_the_preset_the_list_did_not_have(async_client, db_session, bambu):
    """The list before the edit had "PFUSother9" under another name; after, the copy is the new id."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(
        _edit(
            httpx.ReadTimeout("slow"),
            _listing(("PFUSother9", "Other"), (NEW, "Mine 2")),
            before=_listing((OLD, "Mine"), ("PFUSother9", "Other")),
        )
    )

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["setting_id"] == NEW
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == NEW


async def test_a_lost_answer_never_takes_the_deleted_preset_the_list_still_shows(async_client, db_session, bambu):
    """An edit that keeps the name: a lagging list still shows the deleted OLD beside the copy."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(_edit(httpx.ReadTimeout("slow"), _listing((OLD, "Mine"), (NEW, "Mine"))))

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"setting": {"filament_settings_id": '"Mine"'}})

    assert resp.status_code == 200, resp.text
    assert resp.json()["setting_id"] == NEW
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == NEW


async def test_a_copy_the_list_names_late_is_found_on_the_second_read(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit(httpx.ReadTimeout("slow"), _listing(), _listing((NEW, "Mine 2"))))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["setting_id"] == NEW
    assert len(fake.posted) == 1  # nothing restored beside the copy
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == NEW


async def test_a_rename_onto_a_taken_name_is_refused_before_anything_is_deleted(async_client, db_session, bambu):
    """The canonical refusal of upstream #3930, asked of the list first: nothing deleted, nothing moved."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_edit((200, {"setting_id": NEW}), before=_listing((OLD, "Mine"), ("PFUSother9", "Taken"))))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Taken", "setting": {"filament_settings_id": '"Taken"'}}
    )

    # Our own check, made before anything changed: the caller's to change, never retried as Bambu's failure.
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == {
        "error": "preset_name_taken",
        "message": 'A preset named "Taken" exists already – choose another name.',
    }
    assert ("DELETE", f"{SETTINGS}/{OLD}") not in fake.asked
    assert fake.posted == []
    pipeline, spool, pushed = await _read(db_session, ids)
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (OLD, OLD, OLD)


async def test_an_answer_that_names_no_id_is_read_from_the_list(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(_edit((200, {}), _listing((NEW, "Mine 2"))))

    resp = await async_client.put(
        f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {"filament_settings_id": '"Mine 2"'}}
    )

    assert resp.status_code == 200, resp.text
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == NEW


@pytest.mark.parametrize("post", [(200, {"setting_id": NEW}), (400, {"message": "no"})], ids=["saved", "refused"])
async def test_the_mirrors_are_asked_after_the_references_moved(async_client, db_session, bambu, monkeypatch, post):
    """The mirror sync reads a pushed copy's row: it must find it on the new id already."""
    await _sign_in(db_session)
    bambu(_edit([post, (200, {"setting_id": BACK})]))
    calls: list[str] = []
    real_follow, real_changed = cloud_preset_refs.follow, cloud_preset_refs.listings_changed

    async def follow(*args, **kwargs):
        calls.append("follow")
        return await real_follow(*args, **kwargs)

    def changed():
        calls.append("listings_changed")
        real_changed()

    monkeypatch.setattr(cloud_preset_refs, "follow", follow)
    monkeypatch.setattr(cloud_preset_refs, "listings_changed", changed)

    await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert calls == ["follow", "listings_changed"]


@pytest.mark.parametrize("place", ["database", "spoolman"])
async def test_what_could_not_be_moved_is_named_in_the_answer(async_client, db_session, bambu, monkeypatch, place):
    await _sign_in(db_session)
    await _references(db_session)
    bambu(_edit((200, {"setting_id": NEW})))
    if place == "database":
        monkeypatch.setattr(cloud_preset_refs, "_retarget_rows", AsyncMock(side_effect=RuntimeError("locked")))
        _spoolman(monkeypatch, enabled=False)
    else:
        client = _spoolman(monkeypatch)
        client.get_all_spools.side_effect = ConnectionError("Spoolman is down")

    resp = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})

    assert resp.status_code == 200, resp.text  # the cloud edit stands
    assert resp.json()["references_left_behind"] == [place]


# ---------------------------------------------------------------------------
# The editor creates again a preset an edit lost: what named it follows.
# ---------------------------------------------------------------------------

CREATED = "PFUScre0004"


def _create_again(listing) -> dict:
    return {("POST", SETTINGS): (200, {"setting_id": CREATED}), LISTING: listing}


@pytest.mark.parametrize(
    ("listing", "follows", "left"),
    [
        (_listing(("GFL99", "Other")), True, []),  # the list shows the lost id gone
        (_listing((OLD, "Mine")), False, []),  # it is not lost: its references stay with it
        ((500, {}), False, ["database"]),  # unread: nothing moves, and the person is told
    ],
    ids=["gone", "still-listed", "unread"],
)
async def test_creating_a_lost_preset_again_takes_its_references(
    async_client, db_session, bambu, monkeypatch, listing, follows, left
):
    credential = await _sign_in(db_session)
    ids = await _references(db_session)
    bambu(_create_again(listing))
    _spoolman(monkeypatch, enabled=False)
    token = cloud_preset_refs.lost_token(credential, "filament", OLD)

    resp = await async_client.post(
        "/api/v1/cloud/settings",
        json={"type": "filament", "name": "Mine 2", "base_id": "GFSA00", "setting": {}, "replaces_token": token},
    )

    assert resp.status_code == 200, resp.text  # the preset is created whatever the list says
    assert resp.json()["setting_id"] == CREATED
    assert resp.json()["references_left_behind"] == left
    pipeline, spool, pushed = await _read(db_session, ids)
    expected = CREATED if follows else OLD
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (expected,) * 3
    if follows:
        assert spool.slicer_filament_name == "Mine 2"


def _unproven(credential: CredentialSnapshot) -> dict[str, str]:
    """Tokens that prove nothing for ``credential``'s filament presets."""
    signed = cloud_preset_refs.lost_token(credential, "filament", OLD)
    encoded, _signature = signed.split(".")
    return {
        "another-type": cloud_preset_refs.lost_token(credential, "print", OLD),
        "another-account": cloud_preset_refs.lost_token(
            replace(credential, account_identity="another-account"), "filament", OLD
        ),
        "forged": f"{encoded}.{'0' * 64}",
        "a-bare-id": OLD,
    }


@pytest.mark.parametrize(
    "which",
    ["another-type", "another-account", "another-sign-in", "forged", "a-bare-id", "expired", "old-process"],
)
async def test_a_create_moves_only_what_a_proven_loss_names(async_client, db_session, bambu, monkeypatch, which):
    """Without proof that this account lost the id as a preset of this type, nothing moves, and it says so."""
    credential = await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_create_again(_listing(("GFL99", "Other"))))
    if which == "expired":
        token = cloud_preset_refs.lost_token(credential, "filament", OLD)
        clock = cloud_preset_refs.time.monotonic() + cloud_preset_refs.LOST_TOKEN_SECONDS + 1
        # The module's own name only: a frozen ``time.monotonic`` stops the event loop's timers too.
        monkeypatch.setattr(cloud_preset_refs, "time", SimpleNamespace(monotonic=lambda: clock))
    elif which == "old-process":
        token = cloud_preset_refs.lost_token(credential, "filament", OLD)
        monkeypatch.setattr(cloud_preset_refs, "_TOKEN_KEY", b"a key another process drew")
    elif which == "another-sign-in":
        # The edit lost the preset under one Bambu sign-in; Create comes after another.
        token = cloud_preset_refs.lost_token(credential, "filament", OLD)
        await _sign_in_again(db_session)
    else:
        token = _unproven(credential)[which]

    resp = await async_client.post(
        "/api/v1/cloud/settings",
        json={"type": "filament", "name": "Mine 2", "base_id": "GFSA00", "setting": {}, "replaces_token": token},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["references_left_behind"] == ["not_moved"]
    assert LISTING not in fake.asked
    pipeline, spool, pushed = await _read(db_session, ids)
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (OLD, OLD, OLD)


async def test_an_id_named_without_a_token_moves_nothing(async_client, db_session, bambu):
    """``replaces`` is no field: an id a caller names is never a reason to move what names it."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu(_create_again(_listing(("GFL99", "Other"))))

    resp = await async_client.post(
        "/api/v1/cloud/settings",
        json={"type": "filament", "name": "Mine 2", "base_id": "GFSA00", "setting": {}, "replaces": OLD},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["references_left_behind"] == []
    assert LISTING not in fake.asked
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == OLD


async def test_the_lost_edits_token_takes_the_references_to_the_new_preset(
    async_client, db_session, bambu, monkeypatch
):
    """End to end: an edit loses OLD, the editor creates it again with the refusal's token, the references follow."""
    await _sign_in(db_session)
    ids = await _references(db_session)
    _spoolman(monkeypatch, enabled=False)
    bambu(_edit((400, {"message": "The name is taken"})))
    lost = await async_client.put(f"/api/v1/cloud/settings/{OLD}", json={"name": "Mine 2", "setting": {}})
    bambu(_create_again(_listing(("GFL99", "Other"))))

    resp = await async_client.post(
        "/api/v1/cloud/settings",
        json={
            "type": "filament",
            "name": "Mine",
            "base_id": "GFSA00",
            "setting": {},
            "replaces_token": lost.json()["detail"]["lost_token"],
        },
    )

    assert resp.json()["references_left_behind"] == []
    pipeline, spool, pushed = await _read(db_session, ids)
    assert (pipeline.printer_preset_id, spool.slicer_filament, pushed.pushed_cloud_id) == (CREATED,) * 3


async def test_a_plain_create_moves_nothing(async_client, db_session, bambu):
    await _sign_in(db_session)
    ids = await _references(db_session)
    fake = bambu({("POST", SETTINGS): (200, {"setting_id": CREATED})})

    resp = await async_client.post(
        "/api/v1/cloud/settings", json={"type": "filament", "name": "Mine 2", "base_id": "GFSA00", "setting": {}}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["references_left_behind"] == []
    assert LISTING not in fake.asked
    pipeline, _spool, _pushed = await _read(db_session, ids)
    assert pipeline.printer_preset_id == OLD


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
    slicer_presets._cloud_cache[(0, "stale")] = (0.0, None)  # type: ignore[assignment]

    with patch("backend.app.services.filament_push._build_bambu_cloud", new=AsyncMock(return_value=cloud)):
        results = await push_family(db_session, filament_id="Pabc1234")

    assert results[0]["status"] == "updated"
    assert slicer_presets._cloud_cache == {}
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
    # A lost copy leaves the pipeline on its old id, and the person is told.
    assert results[0].get("references_left_behind") == (None if restored else ["database_lost"])


@pytest.mark.parametrize(
    ("spoolman", "renumbered", "lost"),
    [("off", None, ["database_lost"]), ("unread", ["spoolman"], ["database_lost", "spoolman_lost"])],
)
async def test_each_pushed_row_is_told_only_its_own_left_behind(db_session, monkeypatch, spoolman, renumbered, lost):
    """One copy renumbered, one lost: each row says only what still names its own old id."""
    cloud, _row_id, _pipeline_id = await _pushed_family(db_session)
    lost_id = "PFUSlost005"
    first = (await db_session.execute(select(UserFilamentPreset))).scalars().one()
    second = UserFilamentPreset(
        owner_user_id=None,
        bambu_pushed_owner_identity=first.bambu_pushed_owner_identity,
        ecosystem="bambu",
        source="local",
        name="Mine HF",
        family_filament_id="Pabc1234",
        pushed_cloud_id=lost_id,
        push_dirty=True,
    )
    db_session.add_all([second, Spool(material="PETG", slicer_filament=lost_id)])
    await db_session.commit()
    client = _spoolman(monkeypatch, enabled=spoolman != "off")
    client.get_all_spools.side_effect = httpx.ConnectError("no Spoolman")

    async def update_setting(old_id, **_kwargs):
        if old_id == lost_id:
            raise bambu_cloud.BambuCloudUpdateFailed("refused", restored_setting_id=None)
        return {"setting_id": NEW, "name": "Mine"}

    cloud.update_setting.side_effect = update_setting

    with patch("backend.app.services.filament_push._build_bambu_cloud", new=AsyncMock(return_value=cloud)):
        results = await push_family(db_session, filament_id="Pabc1234")

    by_name = {result["name"]: result for result in results}
    assert by_name["Mine"]["status"] == "updated"
    assert by_name["Mine"].get("references_left_behind") == renumbered
    assert by_name["Mine HF"]["references_left_behind"] == lost


async def test_a_push_failure_is_said_in_the_readers_language(async_client, db_session):
    """A push answers 200 with a result per preset: its refusal is translated at the boundary all the same."""
    cloud, _row_id, _pipeline_id = await _pushed_family(db_session)
    cloud.update_setting.side_effect = bambu_cloud.BambuCloudNameTaken(
        'A preset named "Mine" exists already – choose another name.'
    )

    with patch("backend.app.services.filament_push._build_bambu_cloud", new=AsyncMock(return_value=cloud)):
        resp = await async_client.post("/api/v1/filament-families/Pabc1234/push", headers={"X-BamDude-Language": "uk"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["results"][0]["detail"] == "Пресет із назвою «Mine» уже існує – оберіть іншу назву."


async def test_a_push_names_what_it_could_not_move(db_session, monkeypatch):
    cloud, _row_id, _pipeline_id = await _pushed_family(db_session)
    cloud.update_setting.return_value = {"setting_id": NEW, "name": "Mine"}
    client = _spoolman(monkeypatch)
    client.get_all_spools.side_effect = ConnectionError("Spoolman is down")

    with patch("backend.app.services.filament_push._build_bambu_cloud", new=AsyncMock(return_value=cloud)):
        results = await push_family(db_session, filament_id="Pabc1234")

    assert results[0]["references_left_behind"] == ["spoolman"]


async def test_a_push_of_new_presets_drops_the_cached_list(db_session):
    cloud = AsyncMock()
    cloud.is_authenticated = True
    cloud.create_setting.return_value = {"setting_id": NEW}
    slicer_presets._cloud_cache[(0, "stale")] = (0.0, None)  # type: ignore[assignment]

    with patch("backend.app.services.filament_push._build_bambu_cloud", new=AsyncMock(return_value=cloud)):
        await push_blobs(db_session, blobs=[{"name": "Mine"}])

    assert slicer_presets._cloud_cache == {}


async def test_deleting_pushed_copies_drops_the_cached_list(db_session):
    from backend.app.services.filament_authoring import _delete_pushed_copies

    cloud = AsyncMock()
    cloud.is_authenticated = True
    slicer_presets._cloud_cache[(0, "stale")] = (0.0, None)  # type: ignore[assignment]
    mirror = UserFilamentPreset(ecosystem="bambu", source="local", name="Mine", pushed_cloud_id=OLD)

    with patch("backend.app.services.filament_preset_sync._build_bambu_cloud", new=AsyncMock(return_value=cloud)):
        assert await _delete_pushed_copies(db_session, [mirror], None) == 1

    cloud.delete_setting.assert_awaited_once_with(OLD)
    assert slicer_presets._cloud_cache == {}


# ---------------------------------------------------------------------------
# A Flow Rate calibration slices its second pass with its first pass's presets.
# ---------------------------------------------------------------------------


async def test_an_open_calibration_slices_its_second_pass_with_the_new_id(db_session, printer_factory):
    printer = await printer_factory()
    args = {
        "printer_preset": {"source": "cloud", "id": "PFUSprinter"},
        "process_preset": {"source": "local", "id": OLD},  # another preset with the same id string
        "filament_presets": [{"source": "cloud", "id": OLD}],
    }

    def session(status: str) -> CalibrationSession:
        return CalibrationSession(
            printer_id=printer.id,
            cali_mode="flow_rate",
            method="manual",
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            filaments_json="[]",
            status=status,
            dispatch_args_json=json.dumps(args),
        )

    waiting, saved = session("awaiting_user_input"), session("saved")
    db_session.add_all([waiting, saved])
    await db_session.commit()
    waiting_id, saved_id = waiting.id, saved.id

    await cloud_preset_refs.follow(db_session, OLD, NEW)

    db_session.expire_all()
    moved = json.loads((await db_session.get(CalibrationSession, waiting_id)).dispatch_args_json)
    assert moved["filament_presets"] == [{"source": "cloud", "id": NEW}]
    assert moved["process_preset"] == {"source": "local", "id": OLD}
    assert moved["printer_preset"] == {"source": "cloud", "id": "PFUSprinter"}
    # A finished calibration is history: it slices nothing again.
    assert json.loads((await db_session.get(CalibrationSession, saved_id)).dispatch_args_json) == args


async def test_a_spool_name_is_cut_to_its_column(db_session):
    spool = Spool(material="PETG", slicer_filament=OLD, slicer_filament_name="Mine")
    db_session.add(spool)
    await db_session.commit()
    spool_id = spool.id

    await cloud_preset_refs.follow(db_session, OLD, NEW, "M" * 150)

    db_session.expire_all()
    assert (await db_session.get(Spool, spool_id)).slicer_filament_name == "M" * 100


# ---------------------------------------------------------------------------
# Spoolman keeps a spool's preset in its extra fields.
# ---------------------------------------------------------------------------


class _Source:
    enabled, url, generation = True, "http://spoolman.lan:7912", 7


def _spoolman(monkeypatch, *, enabled: bool = True, generations=None) -> AsyncMock:
    """Spoolman behind one settled source snapshot (generation 7); the client the sweep is given."""
    from backend.app.api.routes import spoolman_inventory
    from backend.app.services import spoolman_source, spoolman_source_changes

    source = _Source()
    source.enabled = enabled
    client = AsyncMock()
    monkeypatch.setattr(spoolman_source_changes, "settled_snapshot", AsyncMock(return_value=source))
    seen = iter(generations or [])
    monkeypatch.setattr(spoolman_source, "generation", lambda: next(seen, 7))
    monkeypatch.setattr(spoolman_inventory, "_client_for", AsyncMock(return_value=client))
    return client


def _on(*presets: str) -> list[dict]:
    return [{"id": n, "extra": {"bambu_slicer_filament": json.dumps(p)}} for n, p in enumerate(presets, start=1)]


async def test_spoolman_spools_of_the_old_id_move(db_session, monkeypatch):
    client = _spoolman(monkeypatch)
    client.get_all_spools.return_value = [*_on(OLD, "GFL99"), {"id": 3, "extra": {}}]

    followed = await cloud_preset_refs.follow(db_session, OLD, NEW, "Mine 2")

    assert followed.left_behind == []
    client.get_all_spools.assert_awaited_once_with(allow_archived=True)
    client.ensure_extra_field.assert_awaited_once_with("bambu_slicer_filament_name")
    client.merge_spool_extra.assert_awaited_once_with(
        1, {"bambu_slicer_filament": json.dumps(NEW), "bambu_slicer_filament_name": json.dumps("Mine 2")}
    )


async def test_one_sweep_moves_every_renumbered_preset(db_session, monkeypatch):
    client = _spoolman(monkeypatch)
    client.get_all_spools.return_value = _on(OLD, "PFUSx", "GFL99")

    followed = await cloud_preset_refs.follow_many(db_session, [(OLD, NEW, None), ("PFUSx", "PFUSy", None)])

    assert followed.left_behind == []
    client.get_all_spools.assert_awaited_once()
    assert [c.args for c in client.merge_spool_extra.await_args_list] == [
        (1, {"bambu_slicer_filament": json.dumps(NEW)}),
        (2, {"bambu_slicer_filament": json.dumps("PFUSy")}),
    ]


async def test_a_spoolman_source_change_stops_the_sweep(db_session, monkeypatch):
    client = _spoolman(monkeypatch, generations=[7, 8])
    client.get_all_spools.return_value = _on(OLD, OLD)

    followed = await cloud_preset_refs.follow(db_session, OLD, NEW)

    client.merge_spool_extra.assert_awaited_once()
    assert followed.left_behind == ["spoolman"]


async def test_a_spool_spoolman_refuses_does_not_stop_the_others(db_session, monkeypatch):
    client = _spoolman(monkeypatch)
    client.get_all_spools.return_value = _on(OLD, OLD)
    client.merge_spool_extra.side_effect = [RuntimeError("refused"), None]

    followed = await cloud_preset_refs.follow(db_session, OLD, NEW)

    assert client.merge_spool_extra.await_count == 2
    assert followed.left_behind == ["spoolman"]


async def test_a_spoolman_that_stops_answering_holds_the_answer_no_longer_than_its_bound(db_session, monkeypatch):
    client = _spoolman(monkeypatch)

    async def hangs(**_):
        await asyncio.sleep(30)

    client.get_all_spools.side_effect = hangs
    monkeypatch.setattr(cloud_preset_refs, "SPOOLMAN_SECONDS", 0.05)

    followed = await asyncio.wait_for(cloud_preset_refs.follow(db_session, OLD, NEW), timeout=5)

    assert followed.left_behind == ["spoolman"]


async def test_a_name_field_spoolman_refuses_still_moves_the_ids(db_session, monkeypatch):
    client = _spoolman(monkeypatch)
    client.get_all_spools.return_value = _on(OLD, OLD)
    client.ensure_extra_field.side_effect = RuntimeError("no extra fields here")

    followed = await cloud_preset_refs.follow(db_session, OLD, NEW, "Mine 2")

    assert followed.left_behind == []
    client.ensure_extra_field.assert_awaited_once()
    assert [c.args for c in client.merge_spool_extra.await_args_list] == [
        (1, {"bambu_slicer_filament": json.dumps(NEW)}),
        (2, {"bambu_slicer_filament": json.dumps(NEW)}),
    ]


@pytest.mark.parametrize(
    ("rows", "spools", "left"),
    [(False, [], []), (True, [], ["database_lost"]), (False, ["spool"], ["spoolman_lost"])],
    ids=["named-nowhere", "rows", "spools"],
)
async def test_a_lost_preset_names_what_still_names_it(db_session, monkeypatch, rows, spools, left):
    """No new id: nothing moves, nothing is written, and only a place that names it is reported."""
    client = _spoolman(monkeypatch)
    client.get_all_spools.return_value = _on(*([OLD] if spools else ["GFL99"]))
    if rows:
        await _references(db_session)

    followed = await cloud_preset_refs.follow(db_session, OLD, None)

    assert followed.left_behind == left
    client.merge_spool_extra.assert_not_awaited()


async def test_a_lost_preset_whose_names_cannot_be_read_is_reported(db_session, monkeypatch):
    client = _spoolman(monkeypatch)
    client.get_all_spools.side_effect = ConnectionError("Spoolman is down")
    monkeypatch.setattr(cloud_preset_refs, "_rows_naming", AsyncMock(side_effect=RuntimeError("locked")))

    followed = await cloud_preset_refs.follow(db_session, OLD, None)

    assert followed.left_behind == ["database_lost", "spoolman_lost"]


async def test_no_transaction_is_held_while_spoolman_is_asked(db_session, monkeypatch):
    """The report reads the database, ends that read, and only then waits for Spoolman."""
    await _references(db_session)
    seen: list[bool] = []

    async def spools(**_kwargs):
        seen.append(db_session.in_transaction())
        return _on(OLD)

    _spoolman(monkeypatch).get_all_spools.side_effect = spools

    followed = await cloud_preset_refs.follow(db_session, OLD, None)

    assert seen == [False]
    assert followed.left_behind == ["database_lost", "spoolman_lost"]
    assert followed.by_preset == {OLD: ["database_lost", "spoolman_lost"]}


async def test_spoolman_off_is_not_asked(db_session, monkeypatch):
    from backend.app.api.routes import spoolman_inventory

    _spoolman(monkeypatch, enabled=False)
    client_for = AsyncMock()
    monkeypatch.setattr(spoolman_inventory, "_client_for", client_for)

    followed = await cloud_preset_refs.follow(db_session, OLD, NEW, None)

    client_for.assert_not_awaited()
    assert followed.left_behind == []
