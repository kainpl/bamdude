"""A request from afar meets the fence before its route, and the fields of addresses inside the routes it opens."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from backend.app.api.routes.settings import ADMIN_SETTING_FIELDS
from backend.app.main import app
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.schemas.settings import AppSettingsUpdate
from backend.app.services.cloud_link.store import set_publish_set
from backend.app.services.remote_access.groups import ACTIONS, FULL
from backend.app.services.remote_access.routes import API
from backend.tests.remote_fixtures import client_from_afar, remote_rules, sign_in  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("remote_rules")]

CLOSED_ALWAYS = {
    "POST /auth/setup": {"admin_username": "x", "admin_password": "Str0ng!Passw0rd"},
    "POST /auth/forgot-password": {"email": "a@example.com"},
    "POST /users/me/change-password": {"current_password": "x", "new_password": "Str0ng!Passw0rd"},
    "POST /cameras/": {"name": "x", "url": "rtsp://192.168.1.5/x"},
    "POST /cloud/login": {"email": "a@example.com", "password": "x"},
    "GET /auth/smtp": None,
    "GET /git-backup/config": None,
    "GET /settings/backup": None,
    "POST /cloud-link/pair": {"portal_url": "https://cloud.bamdude.top", "code": "123456"},
}


# What writes nothing and only has a body to read, and a person's own.
OPEN_WITH_NOTHING_OPENED = {
    "POST /auth/login",
    "POST /auth/refresh",
    "POST /auth/logout",
    "POST /auth/media-token",
    "POST /auth/ws-token",
    "POST /auth/2fa/email/send",
    "POST /auth/2fa/verify",
    "POST /auth/oidc/exchange",
    "POST /inbox/read-all",
    "POST /inbox/{item_id}/read",
    "PUT /inbox/subscriptions",
    "DELETE /inbox/{item_id}",
    "DELETE /inbox/",
    "POST /system/printers/{printer_id}/print-state/preview",
    "POST /printers/{printer_id}/refresh-status",
    "POST /printers/{printer_id}/calibration/history/refresh",
    "POST /auto-queue/printer-routing-preview",
    "POST /makerworld/resolve",
    "POST /makerworld/library-status",
    "POST /notification-templates/preview",
    "POST /firmware/batch/preview",
    # What shuts the access itself.
    "POST /cloud-link/remote/disable",
    "POST /cloud-link/remote/end-sessions",
}


def everything(rules, **states):
    rules.take({**dict.fromkeys(ACTIONS, FULL), **states}, None, None)


@pytest.fixture
async def afar(async_client, db_session):
    admin = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    async with client_from_afar((await sign_in(db_session, admin, remote=True)).access_token) as client:
        yield client


def refused(response) -> bool:
    detail = response.json().get("detail") if response.status_code == 403 else None
    return isinstance(detail, dict) and detail["error"] == "remote_not_allowed"


@pytest.mark.parametrize("line", CLOSED_ALWAYS)
async def test_what_is_changed_at_home_alone_is_refused_to_an_administrator(afar, remote_rules, line):  # noqa: F811
    everything(remote_rules)
    method, path = line.split()
    assert refused(await afar.request(method, API + path, json=CLOSED_ALWAYS[line]))


async def test_with_nothing_opened_no_route_that_writes_answers(afar, remote_rules):  # noqa: F811
    """Every writing route of the farm, asked for real: with no body at all, so what answers is the fence."""
    remote_rules.close()
    answered = set()
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith(API):
            continue
        for method in route.methods - {"GET"}:
            line = f"{method} {route.path.removeprefix(API)}"
            if line in OPEN_WITH_NOTHING_OPENED:
                continue
            path = route.path_format
            for name in route.param_convertors:
                path = path.replace("{" + name + "}", "1")
            if not refused(await afar.request(method, path)):
                answered.add(line)
    assert answered == set()


async def test_at_home_the_fence_is_not_there(async_client, remote_rules):  # noqa: F811
    remote_rules.close()
    for path in ("/auth/smtp", "/git-backup/config", "/customers/", "/cameras/"):
        assert not refused(await async_client.get(API + path)), path


async def test_the_next_request_is_judged_by_the_new_list(afar, remote_rules):  # noqa: F811
    everything(remote_rules)
    assert (await afar.post(f"{API}/customers/", json={"name": "One"})).status_code == 200
    everything(remote_rules, workshop="view")
    assert refused(await afar.post(f"{API}/customers/", json={"name": "Two"}))
    assert (await afar.get(f"{API}/customers/")).status_code == 200
    everything(remote_rules, workshop="hidden")
    assert refused(await afar.get(f"{API}/customers/"))
    remote_rules.close()
    assert refused(await afar.get(f"{API}/customers/"))


async def test_updating_and_settings_are_two_groups(afar, async_client, remote_rules):  # noqa: F811
    with (
        patch("backend.app.api.routes.updates._is_docker_environment", return_value=False),
        patch("backend.app.api.routes.updates._perform_update", new_callable=AsyncMock) as perform,
    ):
        everything(remote_rules, settings="view")
        assert (await afar.post(f"{API}/updates/apply", json={"tag_name": "v9.9.9"})).json()["success"] is True
        assert refused(await afar.patch(f"{API}/settings/", json={"currency": "UAH"}))
        perform.reset_mock()
        everything(remote_rules, update="view")
        assert refused(await afar.post(f"{API}/updates/apply", json={"tag_name": "v9.9.9"}))
        perform.assert_not_called()
        assert (await afar.patch(f"{API}/settings/", json={"currency": "UAH"})).status_code == 200


@pytest.mark.parametrize("field", sorted(ADMIN_SETTING_FIELDS))
async def test_a_setting_of_an_address_or_a_sign_in_is_not_changed_from_afar(afar, remote_rules, field):  # noqa: F811
    everything(remote_rules)
    if field not in AppSettingsUpdate.model_fields:
        pytest.skip("not in the body at all")
    now = (await afar.get(f"{API}/settings/")).json().get(field)
    other = {bool: not now, int: 7, list: ["x.example.com"]}.get(type(now), "192.168.1.5")
    response = await afar.patch(f"{API}/settings/", json={field: other})
    assert response.status_code in (403, 422), (now, other, response.text)
    if response.status_code == 403:
        assert refused(response)
    assert (await afar.get(f"{API}/settings/")).json().get(field) == now


async def test_a_printers_camera_and_lights_are_not_pointed_elsewhere_from_afar(
    afar,
    async_client,
    db_session,
    printer_factory,
    remote_rules,  # noqa: F811
):
    everything(remote_rules)
    lights = {"enabled": True, "base_url": "http://192.168.1.60"}
    printer = await printer_factory(external_camera_url="rtsp://192.168.1.50/live", external_camera_enabled=True)
    printer_id, address = printer.id, printer.ip_address
    await set_publish_set(db_session, [printer_id])
    path = f"{API}/printers/{printer_id}"
    saved = await async_client.patch(path, json={"wled_config": lights})
    assert saved.status_code == 200, saved.text
    lights = saved.json()["wled_config"]

    assert (await afar.patch(path, json={"name": "Renamed from afar"})).status_code == 200
    for change in (
        {"ip_address": "203.0.113.5"},  # BamDude signs in there with the printer's access code
        {"ip_address": "203.0.113.5", "access_code": "12345678"},
        {"external_camera_url": "rtsp://203.0.113.5/x"},
        {"external_camera_snapshot_url": "http://203.0.113.5/x.jpg"},
        {"secret_actions": {"external_camera_url": "clear"}, "external_camera_enabled": False},
        {"wled_config": {**lights, "base_url": "http://203.0.113.5"}},
        {"wled_config": None},
    ):
        response = await afar.patch(path, json={"name": "No", **change})
        assert refused(response), (change, response.text)
    # A form that sends back what it was given changes nothing; which light means what is not an address.
    lights["presets"]["printing"] = 3
    kept = {"name": "Kept", "wled_config": lights, "ip_address": address}
    assert (await afar.patch(path, json=kept)).status_code == 200

    db_session.expire_all()
    row = await db_session.get(Printer, printer_id)
    assert (row.name, row.external_camera_url) == ("Kept", "rtsp://192.168.1.50/live")
    assert (row.wled_config["base_url"], row.wled_config["presets"]["printing"]) == ("http://192.168.1.60", 3)


async def test_a_printer_is_added_at_home(afar, remote_rules):  # noqa: F811
    """From afar a person sees the printers that have a place, and a new one has none."""
    everything(remote_rules)
    body = {"name": "New", "serial_number": "00M09A000000001", "ip_address": "192.168.1.9", "access_code": "12345678"}
    with patch("backend.app.api.routes.printers.printer_manager.test_connection", new_callable=AsyncMock) as probe:
        assert refused(await afar.post(f"{API}/printers/", json=body))
        assert refused(await afar.post(f"{API}/printers/diagnostic", json=body))
        probe.assert_not_called()


async def test_nobody_sees_a_printers_access_code_from_afar(
    afar, async_client, db_session, printer_factory, remote_rules
):  # noqa: F811
    everything(remote_rules)
    printer = await printer_factory()
    await set_publish_set(db_session, [printer.id])
    for path in ("/printers/", f"/printers/{printer.id}"):
        assert "12345678" in (await async_client.get(API + path)).text, path
        answer = await afar.get(API + path)
        assert answer.status_code == 200 and "12345678" not in answer.text, path
