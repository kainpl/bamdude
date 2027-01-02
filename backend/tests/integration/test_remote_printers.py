"""From afar a person sees the printers that have a place, and nothing of the others."""

import time

import pytest
from sqlalchemy import delete, insert, select, update

from backend.app.core import database, printer_scope
from backend.app.core.remote_arrival import arriving_from_afar
from backend.app.models.cloud_link import CloudLink, CloudLinkPrinter
from backend.app.models.group import Group, group_printers
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.services import live_authority
from backend.app.services.cloud_link import store
from backend.app.services.printer_queues import ensure_printer_queue
from backend.tests.remote_fixtures import client_from_afar, remote_rules, sign_in  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.integration, pytest.mark.usefixtures("remote_rules")]


@pytest.fixture
async def farm(async_client, db_session, printer_factory, archive_factory):
    """Ten printers: the first three have a place, the fourth is published and waits for one."""
    printers = [(await printer_factory(name=f"P{number}")).id for number in range(10)]
    for printer_id in printers:
        await archive_factory(printer_id, print_name=f"On {printer_id}")
        await ensure_printer_queue(db_session, printer_id)
    link = await store.get_config(db_session)
    link.slots_at = store._utcnow()
    for number, printer_id in enumerate(printers[:4]):
        db_session.add(CloudLinkPrinter(printer_id=printer_id, slot=store.SLOT_OK if number < 3 else "over_limit"))
    await db_session.commit()
    return printers


@pytest.fixture
async def admin(async_client, db_session):
    return (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()


async def _seen(client) -> dict[str, set[int]]:
    async def read(path, **params):
        answer = await client.get(f"/api/v1{path}", params=params)
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()

    return {
        "list": {row["id"] for row in await read("/printers/")},
        "queues": {row["printer_id"] for row in await read("/queues/")},
        "archive": {row["printer_id"] for row in (await read("/archives/", all=True))["data"]},
    }


async def test_an_administrator_from_afar_sees_the_printers_with_a_place(async_client, db_session, farm, admin):
    token = (await sign_in(db_session, admin, remote=True)).access_token
    async with client_from_afar(token) as far:
        assert await _seen(far) == {"list": set(farm[:3]), "queues": set(farm[:3]), "archive": set(farm[:3])}
        for path in ("", "/status"):
            assert (await far.get(f"/api/v1/printers/{farm[0]}{path}")).status_code == 200
            for hidden in farm[3:5]:
                assert (await far.get(f"/api/v1/printers/{hidden}{path}")).status_code == 404
        assert (await far.post(f"/api/v1/printers/{farm[3]}/print/pause")).status_code == 404
        # A printer that is added now has no place yet: it would not be seen.
        assert (await far.get("/api/v1/auth/me")).json()["printers_restricted"] is True
    assert await _seen(async_client) == {"list": set(farm), "queues": set(farm), "archive": set(farm)}
    assert (await async_client.get("/api/v1/auth/me")).json()["printers_restricted"] is False


async def test_a_limited_person_from_afar_sees_their_own_with_a_place(db_session, farm):
    team = Group(name="Team", permissions=["printers:read"], restrict_printers=True)
    person = User(username="worker", password_hash="x", role="user", groups=[team])
    db_session.add(person)
    await db_session.flush()
    await db_session.execute(
        insert(group_printers), [{"group_id": team.id, "printer_id": farm[number]} for number in (2, 3, 7)]
    )
    await db_session.commit()
    token = (await sign_in(db_session, person, remote=True)).access_token
    async with client_from_afar(token) as far:
        assert {row["id"] for row in (await far.get("/api/v1/printers/")).json()} == {farm[2]}


async def test_a_farm_whose_portal_counts_no_places_shows_what_is_published(db_session, farm, admin):
    await db_session.execute(update(CloudLink).values(slots_at=None))
    await db_session.commit()
    with arriving_from_afar():
        assert await printer_scope.user_scope(db_session, admin) == frozenset(farm[:4])
        await db_session.execute(delete(CloudLinkPrinter))
        assert await printer_scope.user_scope(db_session, admin) == frozenset()


async def test_an_open_socket_stops_showing_a_printer_that_lost_its_place(async_client, db_session, farm, admin):
    runtime = live_authority.LiveAuthority()
    captures = {remote: (await sign_in(db_session, admin, remote=remote)).capture for remote in (True, False)}
    handles = {
        remote: runtime.register(
            live_authority.LiveDescriptor(capture, ("websocket:connect",), expires=time.monotonic() + 60)
        )
        for remote, capture in captures.items()
    }

    async def shown(remote):
        outcomes, _ = await runtime._read(list(handles.values()))
        return outcomes[handles[remote]][0].printers

    try:
        assert await shown(True) == frozenset(farm[:3])
        assert await shown(False) is None
        await db_session.execute(
            update(CloudLinkPrinter).where(CloudLinkPrinter.printer_id == farm[0]).values(slot="over_limit")
        )
        await db_session.commit()
        assert await shown(True) == frozenset(farm[1:3])
        assert await shown(False) is None
    finally:
        for handle in handles.values():
            runtime.release(handle)


@pytest.mark.parametrize("remote", [True, False], ids=["from afar", "at home, limited to some printers"])
async def test_a_camera_somebody_opens_changes_nothing_for_their_open_socket(db_session, farm, remote):
    """What a socket may show is compared every second: a difference closes it, and the page loads everything anew."""
    team = Group(name="Team", permissions=["printers:read", "camera:view", "websocket:connect"], restrict_printers=True)
    person = User(username="worker", password_hash="x", role="user", groups=[team])
    db_session.add(person)
    await db_session.flush()
    await db_session.execute(insert(group_printers), [{"group_id": team.id, "printer_id": one} for one in farm[:2]])
    await db_session.commit()
    capture = (await sign_in(db_session, person, remote=remote)).capture
    identity = await db_session.scalar(select(Printer.connector_identity).where(Printer.id == farm[0]))
    runtime, until = live_authority.LiveAuthority(), time.monotonic() + 60
    socket = runtime.register(live_authority.LiveDescriptor(capture, ("websocket:connect",), expires=until))
    camera = runtime.register(
        live_authority.LiveDescriptor(
            capture, ("camera:view",), expires=until, printer_id=farm[0], printer_identity=identity
        )
    )
    try:
        alone, _ = await runtime._read([socket])
        beside, _ = await runtime._read([socket, camera])
        assert alone[socket][0].printers == frozenset(farm[:2])
        assert beside[socket][0] == alone[socket][0]
    finally:
        runtime.release(socket)
        runtime.release(camera)


async def test_a_job_put_from_afar_may_go_to_any_printer(async_client, db_session, farm, admin):
    """The AutoQueue places a job by its author's reach, not by the side it was put from."""
    issued = await sign_in(db_session, admin, remote=True)
    async with database.async_session() as db:
        # The author's own record, as the request that put the job has it.
        person = await db.get(User, admin.id)
        person.remote_limits = issued.capture.limits
        assert await printer_scope.user_scope(db, person) == frozenset(farm[:3])
        with arriving_from_afar():
            assert await printer_scope.author_scope(db, admin.id) is None
