"""The mark of a request from afar lasts as long as the request."""

import asyncio

from backend.app.core.remote_arrival import arrived_remote, arriving_from_afar, limits_here
from backend.app.models.user import User
from backend.app.services.remote_access import rules
from backend.app.services.remote_access.groups import CLOSED


async def test_a_helper_sees_the_mark_and_what_outlives_the_request_does_not():
    go, seen = asyncio.Event(), []

    async def helper():
        seen.append(arrived_remote())
        await go.wait()
        seen.append(arrived_remote())

    with arriving_from_afar():
        task = asyncio.create_task(helper())
        await asyncio.sleep(0)
        seen.append(await asyncio.to_thread(arrived_remote))
    go.set()
    await task
    assert seen == [True, True, False]
    assert not arrived_remote()


async def test_two_requests_at_once_keep_their_own_sides():
    async def one(far: bool):
        if not far:
            await asyncio.sleep(0)
            return arrived_remote()
        with arriving_from_afar():
            await asyncio.sleep(0)
            return arrived_remote()

    assert await asyncio.gather(one(True), one(False), one(True)) == [True, False, True]


def test_the_list_is_in_force_only_while_the_access_is_open(monkeypatch):
    now = [0.0]
    current = rules.RemoteRules(lambda: now[0])
    monkeypatch.setattr(rules, "current", current)
    assert limits_here() is None  # at home there is no list
    with arriving_from_afar():
        assert limits_here() is CLOSED
        current.take({"settings": "full"}, 10, None)
        assert limits_here().allows("settings:update")
        now[0] = 10.0
        assert limits_here() is CLOSED
        current.take({"settings": "full"}, None, None)
        assert limits_here().allows("settings:update")
        current.close()
        assert limits_here() is CLOSED


def test_the_rights_of_an_administrator_without_the_list():
    person = User(username="a", role="admin", is_active=True)
    assert person.is_admin and person.get_permissions() == set()  # as the page has always been told at home
    with arriving_from_afar():
        assert person.is_administrator and not person.is_admin
        assert not person.has_permission("queue:create")
        assert not person.has_any_permission("queue:create", "orders:update")
        assert not person.has_all_permissions("printers:read", "queue:create")
        assert person.has_all_permissions("printers:read", "websocket:connect")
