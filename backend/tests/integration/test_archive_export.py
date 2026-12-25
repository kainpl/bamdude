"""The archive export is the archive list: every filter, the sort, by a one-time link.

Three doors: ``GET /archives/export`` (headers — API keys and scripts),
``POST /archives/export/link`` (a browser session asks for a one-time URL) and
``GET /archives/export/dl/{grant}/{filename}`` (the browser's own download: a
navigation carries no header, the grant is the credential, bound to the
export's parameters). The door with no gate reads who may see what again from
the person the grant names.
"""

import asyncio
import csv
import dataclasses
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.app.core import timezones
from backend.app.models.group import Group
from backend.app.models.library import LibraryFile
from backend.app.models.project import Project
from backend.app.models.user import User
from backend.app.services import table_export
from backend.app.services.archive_list_query import ArchiveListFilters
from backend.tests.integration.test_workshop_library_rights import _jwt, _key, _user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

ZONE = {"X-Client-Timezone": "Europe/Kyiv"}


@pytest.fixture(autouse=True)
def _scratch(monkeypatch, tmp_path):
    monkeypatch.setattr(table_export.settings, "base_dir", tmp_path)
    return tmp_path / table_export.SCRATCH_DIRNAME


def _bare_client() -> AsyncClient:
    """A browser following a link: no Authorization header at all."""
    from backend.app.main import app

    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _ids(response) -> list[int]:
    assert response.status_code == 200, response.text
    rows = list(csv.reader(StringIO(response.content.decode("utf-8"))))
    return [int(row[0]) for row in rows[1:]]


@pytest.fixture
async def farm(db_session, printer_factory, archive_factory):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    a = await printer_factory(name="Alpha")
    b = await printer_factory(name="Beta")
    project = Project(name="Lamps")
    library_file = LibraryFile(filename="lamp.3mf", file_path="lamp.3mf", file_size=1, file_type="3mf")
    db_session.add_all([project, library_file])
    await db_session.commit()

    def made(days: float):
        return now - timedelta(days=days)

    rows = [
        {"printer_id": a.id, "print_name": "Lamp shade", "created_at": made(0.1), "is_favorite": True, "tags": "gift",
             "filament_type": "PLA", "filament_color": "#FF0000", "cost": 2.5, "content_hash": "h1",
             "project_id": project.id, "library_file_id": library_file.id},
        {"printer_id": a.id, "print_name": "Lamp base", "created_at": made(3), "status": "failed", "filament_type": "PETG",
             "filament_color": "#00FF00", "cost": 1.0, "content_hash": "h1"},
        {"printer_id": b.id, "print_name": "Hook", "created_at": made(10), "filament_type": "PLA,PETG",
             "filament_color": "#FF0000,#00FF00", "tags": "gift,home", "cost": None, "content_hash": "h2"},
        {"printer_id": b.id, "print_name": "Clip", "created_at": made(40), "status": "archived", "filament_type": "ABS"},
        {"printer_id": b.id, "print_name": "Vase", "created_at": made(70), "status": "cancelled", "is_favorite": True,
             "cost": 7.0, "content_hash": "h2"},
    ]  # fmt: skip
    archives = [await archive_factory(**row) for row in rows]
    return {"a": a, "b": b, "project": project, "library_file": library_file, "archives": archives, "now": now}


def _today_minus(days: int) -> str:
    return (datetime.now(timezones.zone_named("Europe/Kyiv")).date() - timedelta(days=days)).isoformat()


_CASES = {
    "none": {},
    "printer_id": {"printer_id": "a"},
    "project_id": {"project_id": "project"},
    "library_file_id": {"library_file_id": "library_file"},
    "date_from": {"date_from": _today_minus(5)},
    "date_to": {"date_to": _today_minus(5)},
    "search": {"search": "lamp"},
    "collection-favorites": {"collection": "favorites"},
    "collection-printed": {"collection": "printed"},
    "collection-failed": {"collection": "failed"},
    "collection-duplicates": {"collection": "duplicates"},
    "collection-recent": {"collection": "recent"},
    "collection-this-week": {"collection": "this-week"},
    "collection-this-month": {"collection": "this-month"},
    "material": {"material": "PETG"},
    "colors": {"colors": "#FF0000"},
    "color_mode": {"colors": "#FF0000,#00FF00", "color_mode": "and"},
    "favorites_only": {"favorites_only": "true"},
    "hide_failed": {"hide_failed": "true"},
    "hide_duplicates": {"hide_duplicates": "true"},
    "tag": {"tag": "home"},
    "outcome": {"outcome": "unchecked"},
    "sort-name": {"sort_by": "name-asc"},
    "sort-printer": {"sort_by": "printer-desc"},
    "sort-cost": {"sort_by": "cost-desc"},
}


async def test_every_list_filter_has_a_case():
    """A new filter of the list must be proven in the export too: add its case above."""
    covered = {key for case in _CASES.values() for key in case}
    assert {f.name for f in dataclasses.fields(ArchiveListFilters)} <= covered


@pytest.mark.parametrize("case", list(_CASES))
async def test_export_rows_equal_the_list(async_client, farm, case):
    params = {k: (str(farm[v].id) if v in farm else v) for k, v in _CASES[case].items()}

    listed = await async_client.get("/api/v1/archives/", params={**params, "all": "true"}, headers=ZONE)
    assert listed.status_code == 200, listed.text
    exported = await async_client.get(
        "/api/v1/archives/export", params={**params, "format": "csv", "fields": "id"}, headers=ZONE
    )

    assert _ids(exported) == [row["id"] for row in listed.json()["data"]]


async def test_export_includes_archived_status_rows(async_client, farm):
    clip = farm["archives"][3]
    exported = await async_client.get("/api/v1/archives/export", params={"fields": "id"})
    assert clip.id in _ids(exported)


async def test_export_of_nothing_is_a_header_only_file(async_client, farm):
    from openpyxl import load_workbook

    csv_file = await async_client.get("/api/v1/archives/export", params={"search": "no such print"})
    assert csv_file.status_code == 200, csv_file.text
    assert len(csv_file.content.decode("utf-8").splitlines()) == 1

    xlsx = await async_client.get("/api/v1/archives/export", params={"search": "no such print", "format": "xlsx"})
    assert xlsx.status_code == 200, xlsx.text
    assert load_workbook(BytesIO(xlsx.content)).active.max_row == 1


async def test_export_honours_the_csv_locale(async_client, farm):
    response = await async_client.get(
        "/api/v1/archives/export",
        params={"fields": "id,cost", "delimiter": "semicolon", "decimal": "comma", "encoding": "utf-8-bom",
                "sort_by": "cost-desc"},
    )  # fmt: skip
    assert response.status_code == 200, response.text
    assert response.content.startswith("\ufeff".encode())
    rows = list(csv.reader(StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
    assert rows[1][1] == "7,0"


async def test_default_export_carries_the_parts_and_the_total_beside_cost(
    async_client, printer_factory, archive_factory
):
    """«Cost» keeps its meaning (the filament); the energy, the wear and the total the archive shows
    follow it (spec archive-total-cost)."""
    printer = await printer_factory(name="Alpha")
    await archive_factory(printer.id, print_name="Lamp", cost=2.5, energy_cost=0.5, wear_cost=0.25)
    await archive_factory(printer.id, print_name="Unpriced", cost=None)

    response = await async_client.get("/api/v1/archives/export", params={"format": "csv", "sort_by": "cost-desc"})
    assert response.status_code == 200, response.text
    header, *rows = list(csv.reader(StringIO(response.content.decode("utf-8"))))

    at = header.index("Cost")
    assert header[at : at + 4] == ["Cost", "Energy Cost", "Wear Cost", "Total Cost"]
    assert rows[0][at : at + 4] == ["2.5", "0.5", "0.25", "3.25"]
    assert rows[1][at : at + 4] == ["", "", "", ""]


async def _link(client, params=None, headers=None) -> str:
    response = await client.post("/api/v1/archives/export/link", json=params or {}, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["expires_in"] > 0
    return body["url"]


async def test_link_then_dl_gives_the_file(async_client, farm, _scratch):
    url = await _link(async_client, {"fields": "id", "printer_id": farm["a"].id})
    header_door = await async_client.get("/api/v1/archives/export", params={"fields": "id", "printer_id": farm["a"].id})

    async with _bare_client() as browser:
        first = await browser.get(url)
        again = await browser.get(url)

    assert first.status_code == 200, first.text
    assert "attachment" in first.headers["content-disposition"]
    assert first.content == header_door.content
    assert again.status_code in (401, 404)
    assert "download-failed.txt" in again.headers["content-disposition"]
    assert not _scratch.exists() or list(_scratch.iterdir()) == []


async def test_a_client_that_leaves_mid_download_leaves_no_file(async_client, farm, _scratch):
    """The link's door sends through the live-media body, which closes the file and then drops it."""
    from backend.app.main import app

    url = await _link(async_client, {"fields": "id", "printer_id": farm["a"].id})
    path, _, query = url.partition("?")
    sending, left = asyncio.Event(), asyncio.Event()
    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await left.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200, message
        elif not sending.is_set():
            assert len(list(_scratch.iterdir())) == 1
            sending.set()
            await asyncio.Event().wait()  # a client that reads nothing more

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(b"host", b"test")],
        "client": ("127.0.0.1", 5123),
        "server": ("test", 80),
    }
    download = asyncio.create_task(app(scope, receive, send))
    await asyncio.wait_for(sending.wait(), 20)
    left.set()
    await asyncio.wait([download], timeout=20)
    assert download.done()
    assert list(_scratch.iterdir()) == []


@pytest.mark.parametrize(
    "edit", [("printer_id", "b"), ("sort_by", "name-asc"), ("tz", "America/New_York"), ("fields", "id,cost")]
)
async def test_dl_refuses_edited_query(async_client, farm, edit):
    url = await _link(async_client, {"fields": "id", "printer_id": farm["a"].id}, headers=ZONE)
    key, value = edit
    value = str(farm[value].id) if value in farm else value
    base, _, query = url.partition("?")
    kept = [part for part in query.split("&") if not part.startswith(f"{key}=")]
    edited = f"{base}?{'&'.join([*kept, f'{key}={value}'])}"

    async with _bare_client() as browser:
        response = await browser.get(edited)

    assert response.status_code == 404
    assert "download-failed.txt" in response.headers["content-disposition"]


@pytest.mark.parametrize("edit", [("date_from", "x"), ("format", "pdf")])
async def test_dl_answers_a_malformed_query_as_a_failed_download(async_client, farm, edit):
    """The browser saves whatever comes back: a refusal is download-failed.txt, never JSON in a .csv."""
    url = await _link(async_client, {"fields": "id"}, headers=ZONE)
    key, value = edit
    base, _, query = url.partition("?")
    kept = [part for part in query.split("&") if not part.startswith(f"{key}=")]

    async with _bare_client() as browser:
        response = await browser.get(f"{base}?{'&'.join([*kept, f'{key}={value}'])}")

    assert response.status_code == 404
    assert "download-failed.txt" in response.headers["content-disposition"]


async def test_dl_answers_a_failure_while_writing_as_a_failed_download(async_client, farm, monkeypatch):
    url = await _link(async_client, {"fields": "id"}, headers=ZONE)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr("backend.app.api.routes.archives.write_archive_export", broken)
    async with _bare_client() as browser:
        response = await browser.get(url)

    assert response.status_code == 500
    assert "download-failed.txt" in response.headers["content-disposition"]
    assert "database" not in response.text


async def test_dl_cuts_days_in_the_link_zone(async_client, printer_factory, archive_factory, monkeypatch):
    """Kyiv in December is UTC+2: 1 December there runs from 22:00 UTC on 30 November."""
    monkeypatch.setattr(timezones, "server_timezone", lambda: timezone.utc)
    printer = await printer_factory()
    before = await archive_factory(printer.id, created_at=datetime(2026, 11, 30, 21, 59))
    inside = await archive_factory(printer.id, created_at=datetime(2026, 11, 30, 22, 1))

    url = await _link(async_client, {"fields": "id", "date_from": "2026-12-01", "date_to": "2026-12-01"}, ZONE)
    async with _bare_client() as browser:
        ids = _ids(await browser.get(url))

    assert inside.id in ids
    assert before.id not in ids


async def _limited_person(db_session, farm) -> tuple[User, Group, dict]:
    user = await _user(db_session, "olena", ["archives:read_all", "archives:read_own"])
    team = Group(name="Team A+B", permissions=[], restrict_printers=True)
    db_session.add(team)
    await db_session.flush()
    from backend.app.models.group import group_printers

    await db_session.execute(
        group_printers.insert(), [{"group_id": team.id, "printer_id": p.id} for p in (farm["a"], farm["b"])]
    )
    user = (await db_session.execute(select(User).where(User.id == user.id))).scalar_one()
    user.groups.append(team)
    await db_session.commit()
    return user, team, await _jwt("olena")


async def test_dl_rereads_scope_and_ownership(async_client, db_session, farm):
    user, team, headers = await _limited_person(db_session, farm)
    own_on_a = farm["archives"][0]
    own_on_a.created_by_id = user.id
    await db_session.commit()

    url = await _link(async_client, {"fields": "id"}, headers=headers)
    narrowed_url = await _link(async_client, {"fields": "id", "printer_id": farm["b"].id}, headers=headers)

    # Before the download: B leaves the team, and read_all leaves the person.
    from backend.app.models.group import group_printers

    await db_session.execute(
        group_printers.delete().where(group_printers.c.group_id == team.id, group_printers.c.printer_id == farm["b"].id)
    )
    own_group = (await db_session.execute(select(Group).where(Group.name == "grp-olena"))).scalar_one()
    own_group.permissions = ["archives:read_own"]
    await db_session.commit()

    async with _bare_client() as browser:
        ids = _ids(await browser.get(url))
        refused = await browser.get(narrowed_url)

    assert ids == [own_on_a.id]
    assert refused.status_code == 404
    assert "download-failed.txt" in refused.headers["content-disposition"]


async def test_dl_refuses_a_person_with_no_archive_right_left(async_client, db_session, farm):
    user, _team, headers = await _limited_person(db_session, farm)
    url = await _link(async_client, {"fields": "id"}, headers=headers)
    own_group = (await db_session.execute(select(Group).where(Group.name == "grp-olena"))).scalar_one()
    own_group.permissions = []
    await db_session.commit()

    async with _bare_client() as browser:
        response = await browser.get(url)

    assert response.status_code == 403
    assert "download-failed.txt" in response.headers["content-disposition"]


async def test_link_refuses_api_key(async_client, db_session, farm):
    admin = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    raw = await _key(db_session, admin, can_read_status=True)

    async with _bare_client() as client:
        response = await client.post("/api/v1/archives/export/link", json={}, headers={"X-API-Key": raw})
        header_door = await client.get("/api/v1/archives/export", params={"fields": "id"}, headers={"X-API-Key": raw})

    assert response.status_code == 403
    assert header_door.status_code == 200, header_door.text


async def test_scratch_is_empty_after_a_failure(async_client, farm, monkeypatch, _scratch):
    from backend.app.services import export

    def broken(self, archive, queue_item_id, fields):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(export.ExportService, "_archive_to_row", broken)
    with pytest.raises(RuntimeError):
        await async_client.get("/api/v1/archives/export", params={"fields": "id"})

    assert not _scratch.exists() or list(_scratch.iterdir()) == []


async def test_default_export_names_the_colour_the_person_and_the_job(
    async_client, db_session, printer_factory, archive_factory
):
    """Upstream #3342. The job is the queue row that printed it: a repeat queued from this print names it as
    its source and is no job of this print, nor is one queued before it that never started."""
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.services.printer_queues import ensure_printer_queue

    printer = await printer_factory(name="Alpha")
    person = User(username="olena", password_hash="x", role="user")
    db_session.add(person)
    await db_session.commit()
    started = datetime(2026, 12, 1, 10, 0)
    lamp = await archive_factory(
        printer.id, print_name="Lamp", filament_color="#FF0000", created_by_id=person.id, created_at=started
    )
    own = await archive_factory(
        printer.id, print_name="Own print", filament_color=None, created_at=started - timedelta(1)
    )
    queue = await ensure_printer_queue(db_session, printer.id)

    def job(created: datetime, status: str, started_at: datetime | None, archive=lamp, **values) -> PrintQueueItem:
        return PrintQueueItem(
            queue_id=queue.id,
            archive_id=archive.id,
            status=status,
            created_at=created,
            started_at=started_at,
            **values,
        )

    printed = job(started - timedelta(hours=1), "completed", started)
    never_ran = job(started - timedelta(hours=2), "cancelled", None)
    repeat_failed = job(started + timedelta(hours=3), "failed", started + timedelta(hours=4))
    # The row a print started at the printer holds while it runs is no job of the queue.
    holding = job(own.created_at, "completed", own.created_at, own, origin="external")
    db_session.add_all([never_ran, printed, repeat_failed, holding])
    await db_session.commit()

    response = await async_client.get("/api/v1/archives/export", params={"format": "csv", "sort_by": "date-desc"})
    assert response.status_code == 200, response.text
    rows = csv.DictReader(StringIO(response.content.decode("utf-8")))
    columns = ("Print Name", "Filament Colour", "Started By", "Queue Item ID")
    assert [tuple(row[column] for column in columns) for row in rows] == [
        ("Lamp", "#FF0000", "olena", str(printed.id)),
        ("Own print", "", "", ""),
    ]
