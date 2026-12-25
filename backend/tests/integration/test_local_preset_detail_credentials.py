"""A local preset's detail and its printer connection credentials (upstream security #23).

The detail is for those who may change presets, and the connection credentials it can hold are
shown as the placeholder. Saving a preset read that way keeps the stored credentials.
"""

import json

import pytest

from backend.app.core.permissions import Permission
from backend.app.models.group import Group
from backend.app.models.local_preset import LocalPreset
from backend.app.models.user import User
from backend.app.services.preset_secrets import SECRET_PLACEHOLDER
from backend.tests.auth_helpers import mint_test_access

pytestmark = pytest.mark.integration

CONNECTION = {
    "printhost_apikey": "12345678",
    "printhost_password": "printer-password",
    "printhost_user": "bambu",
    "print_host": "http://bambu:url-password@192.0.2.10",
}


@pytest.fixture
async def preset(db_session):
    row = LocalPreset(
        name="Lab printer",
        preset_type="printer",
        source="manual",
        setting=json.dumps({"name": "Lab printer", "nozzle_diameter": ["0.4"], **CONNECTION}),
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def _headers(db_session, name: str, *permissions: Permission) -> dict:
    group = Group(name=f"preset {name}", permissions=[p.value for p in permissions])
    user = User(username=f"preset-{name}", role="user", is_active=True, password_hash="unused", groups=[group])
    db_session.add(user)
    await db_session.commit()
    return {"Authorization": f"Bearer {await mint_test_access(db_session, username=user.username)}"}


async def test_a_reader_can_list_but_not_open_a_preset(committing_client, db_session, preset):
    reader = await _headers(db_session, "reader", Permission.SETTINGS_READ, Permission.INVENTORY_READ)

    listed = await committing_client.get("/api/v1/local-presets/", headers=reader)
    assert listed.status_code == 200
    assert [p["id"] for p in listed.json()["printer"]] == [preset.id]
    assert "setting" not in listed.json()["printer"][0]

    assert (await committing_client.get(f"/api/v1/local-presets/{preset.id}", headers=reader)).status_code == 403


async def test_the_detail_shows_credentials_as_the_placeholder(committing_client, preset):
    detail = await committing_client.get(f"/api/v1/local-presets/{preset.id}")

    assert detail.status_code == 200, detail.text
    setting = detail.json()["setting"]
    for key in ("printhost_apikey", "printhost_password", "printhost_user"):
        assert setting[key] == SECRET_PLACEHOLDER, key
    assert setting["nozzle_diameter"] == ["0.4"]
    for secret in ("12345678", "printer-password", "url-password"):
        assert secret not in detail.text


async def test_saving_what_was_read_keeps_the_credentials(committing_client, preset, db_session):
    setting = (await committing_client.get(f"/api/v1/local-presets/{preset.id}")).json()["setting"]
    setting["nozzle_diameter"] = ["0.6"]

    saved = await committing_client.put(f"/api/v1/local-presets/{preset.id}", json={"setting": setting})

    assert saved.status_code == 200, saved.text
    await db_session.refresh(preset)
    stored = json.loads(preset.setting)
    assert stored["nozzle_diameter"] == ["0.6"]
    assert {key: stored[key] for key in CONNECTION} == CONNECTION


async def test_new_credentials_are_saved(committing_client, preset, db_session):
    setting = (await committing_client.get(f"/api/v1/local-presets/{preset.id}")).json()["setting"]
    setting["printhost_apikey"] = "87654321"

    saved = await committing_client.put(f"/api/v1/local-presets/{preset.id}", json={"setting": setting})

    assert saved.status_code == 200, saved.text
    await db_session.refresh(preset)
    stored = json.loads(preset.setting)
    assert stored["printhost_apikey"] == "87654321"
    assert stored["printhost_password"] == "printer-password"


async def test_logins_inside_a_list_of_urls_are_masked_and_kept():
    from backend.app.services.preset_secrets import mask_preset, unmask_preset

    stored = {"host": ["http://u:secret@192.0.2.1", "plain"], "printhost_user": "", "inherits": "Base"}
    shown = mask_preset(stored)

    assert "secret" not in json.dumps(shown)
    # An empty credential is not one: the page must not show a placeholder for a login nobody set.
    assert shown["printhost_user"] == ""
    assert unmask_preset(shown, stored) == stored
    # A preset whose stored content could not be read is taken as it was sent.
    assert unmask_preset(shown, None) == shown


async def test_a_filament_preset_without_a_type_takes_the_one_its_name_states(committing_client, db_session):
    """Upstream #4006: PETG-CF is not PETG, and saving the preset does not lose the type."""
    created = await committing_client.post(
        "/api/v1/local-presets/",
        json={"name": "Eryone PETG-CF Matte", "preset_type": "filament", "setting": {"nozzle_temperature": ["250"]}},
    )
    assert created.status_code == 200, created.text
    assert created.json()["filament_type"] == "PETG-CF"

    saved = await committing_client.put(
        f"/api/v1/local-presets/{created.json()['id']}", json={"setting": {"nozzle_temperature": ["255"]}}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["filament_type"] == "PETG-CF"

    named = await committing_client.post(
        "/api/v1/local-presets/",
        json={"name": "Eryone PETG-CF", "preset_type": "filament", "setting": {"filament_type": ["PETG"]}},
    )
    assert named.json()["filament_type"] == "PETG"  # what the settings say stands

    db_session.add(LocalPreset(name="Old PLA-CF", preset_type="filament", source="orcaslicer", setting="{}"))
    db_session.add(LocalPreset(name="0.20mm PLA", preset_type="process", source="orcaslicer", setting="{}"))
    await db_session.commit()
    listed = (await committing_client.get("/api/v1/local-presets/")).json()
    assert {p["name"]: p["filament_type"] for p in listed["filament"]}["Old PLA-CF"] == "PLA-CF"
    assert listed["process"][0]["filament_type"] is None
