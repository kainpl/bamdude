"""The bug report's environment: what the install can see of itself, and the survey its operator keeps."""

import pytest
from pydantic import ValidationError

from backend.app.core.permissions import Permission
from backend.app.schemas.bug_report import EnvironmentSurvey
from backend.app.services.bug_report import load_survey, save_survey
from backend.tests.auth_helpers import mint_test_access

pytestmark = pytest.mark.integration


async def test_environment_returns_detected_facts_and_no_survey(async_client):
    response = await async_client.get("/api/v1/bug-report/environment")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["database_mode"] in {"sqlite", "embedded_child", "embedded_service", "external_postgres"}
    assert set(body["container"]) == {"in_container", "runtime"}
    assert isinstance(body["container"]["in_container"], bool)
    assert set(body["os"]) == {"platform", "release", "architecture"}
    assert body["survey"] is None


async def test_survey_round_trips_through_settings(async_client, db_session):
    survey = EnvironmentSurvey(
        install_method="compose", host="other", host_other="TrueNAS SCALE VM", front="reverse_proxy", notes="Traefik"
    )
    await save_survey(db_session, survey)
    await db_session.commit()

    assert await load_survey(db_session) == survey
    body = (await async_client.get("/api/v1/bug-report/environment")).json()
    assert body["survey"]["host_other"] == "TrueNAS SCALE VM"
    assert body["survey"]["database_location"] is None


def test_survey_rejects_unknown_choice():
    with pytest.raises(ValidationError):
        EnvironmentSurvey(install_method="kubernetes")


def test_survey_rejects_unknown_field():
    with pytest.raises(ValidationError):
        EnvironmentSurvey(hypervisor="esxi")


def test_survey_bounds_free_text():
    with pytest.raises(ValidationError):
        EnvironmentSurvey(host="other", host_other="x" * 201)
    with pytest.raises(ValidationError):
        EnvironmentSurvey(notes="x" * 1001)


async def test_a_stored_survey_that_no_longer_parses_reads_as_none(db_session):
    from backend.app.api.routes.settings import set_setting
    from backend.app.services.bug_report import SURVEY_SETTING_KEY

    await set_setting(db_session, SURVEY_SETTING_KEY, '{"install_method": "retired-choice"}')
    await db_session.commit()

    assert await load_survey(db_session) is None


async def test_environment_needs_settings_read(async_client, db_session):
    from backend.tests.integration.test_api_key_owner_authority import _user

    await _user(db_session, "printers_only", [Permission.PRINTERS_READ.value])
    headers = {"Authorization": "Bearer " + await mint_test_access(db_session, username="printers_only")}

    response = await async_client.get("/api/v1/bug-report/environment", headers=headers)

    assert response.status_code == 403
