"""A printer status names the job it runs the same way over REST and over the live push.

The page loads ``/printers/{id}/status`` and merges every push over it under one cache
key. The REST answer carried the printer's own names (the file it was sent,
``LTS_Respooler_(V4)``), the push the bound run's archive (``LTS Respooler - Motorized
Filament Winder``), so the printer card and the queue row switched between the two
(owner's report, 2026-12-12). Both now answer through ``live_projection.job_names``: the
run's archive for a caller who may read it, nothing otherwise.
"""

from __future__ import annotations

import secrets

import pytest
from httpx import AsyncClient

from backend.app.api.routes import printers
from backend.app.services import live_projection
from backend.app.services.bambu_mqtt import PrinterState
from backend.app.services.live_authority import Entitlements
from backend.app.services.print_run_binding import bind_print_run, discard_print_run
from backend.app.services.printer_manager import printer_manager
from backend.tests.auth_helpers import mint_test_access

_PW = "Aa1!" + secrets.token_urlsafe(12)  # pragma: allowlist secret

SENT = "LTS_Respooler_(V4)"
TITLE = "LTS Respooler - Motorized Filament Winder"
FILE = "LTS Respooler (V4).gcode.3mf"
ARCHIVE_NAMES = {"current_print": TITLE, "subtask_name": TITLE, "gcode_file": FILE}
NO_NAMES = {"current_print": None, "subtask_name": None, "gcode_file": None}


async def _headers(token: str | None = None) -> dict:
    return {"Authorization": f"Bearer {token or await mint_test_access(username='test_admin')}"}


async def _user(client: AsyncClient, username: str, permissions: list[str]) -> tuple[dict, int]:
    admin = await _headers()
    group = await client.post(
        "/api/v1/groups/", headers=admin, json={"name": f"g_{username}", "permissions": permissions}
    )
    assert group.status_code == 201, group.text
    user = await client.post(
        "/api/v1/users/",
        headers=admin,
        json={"username": username, "password": _PW, "role": "user", "group_ids": [group.json()["id"]]},
    )
    assert user.status_code == 201, user.text
    login = await client.post("/api/v1/auth/login", json={"username": username, "password": _PW})
    assert login.status_code == 200, login.text
    return await _headers(login.json()["access_token"]), user.json()["id"]


def _running() -> PrinterState:
    state = PrinterState()
    state.connected = True
    state.state = "RUNNING"
    state.subtask_name = SENT
    state.current_print = SENT
    state.gcode_file = "/data/Metadata/plate_1.gcode"
    return state


@pytest.fixture
def printing(monkeypatch, printer_factory, archive_factory):
    """A P1S running the print of an archive, bound as our dispatch binds it."""
    bound: list[tuple[int, int]] = []

    async def start(*, owner: int | None, identity: str | None = None, bind: bool = True):
        printer = await printer_factory(name="P1S", model="P1S")
        archive = await archive_factory(
            printer.id, print_name=TITLE, filename=FILE, status="printing", created_by_id=owner
        )
        monkeypatch.setattr(printers.printer_manager, "get_status", lambda _id: _running())
        if bind:
            bind_print_run(
                printer_manager,
                printer_id=printer.id,
                archive_id=archive.id,
                observed_subtask_id=None,
                archive_identity=identity or archive.recovery_identity,
                client_generation=None,
                origin="dispatch",
                listed=True,
            )
            bound.append((printer.id, archive.id))
        return printer, archive

    yield start
    for printer_id, archive_id in bound:
        discard_print_run(printer_manager, printer_id, archive_id)


def _names(answer: dict) -> dict:
    return {key: answer[key] for key in ("current_print", "subtask_name", "gcode_file")}


@pytest.mark.asyncio
@pytest.mark.integration
class TestTheRestStatusNamesTheRunsArchive:
    async def test_a_reader_of_every_archive_is_told_the_archives_names(self, async_client, printing):
        headers, _ = await _user(async_client, "names_all", ["printers:read", "archives:read_all"])
        printer, _archive = await printing(owner=None)

        answer = await async_client.get(f"/api/v1/printers/{printer.id}/status", headers=headers)

        assert answer.status_code == 200, answer.text
        assert _names(answer.json()) == ARCHIVE_NAMES

    async def test_the_batch_answer_names_it_the_same_way(self, async_client, printing):
        headers, _ = await _user(async_client, "names_batch", ["printers:read", "archives:read_all"])
        printer, _archive = await printing(owner=None)

        answer = await async_client.get(f"/api/v1/printers/status/batch?ids={printer.id}", headers=headers)

        assert answer.status_code == 200, answer.text
        assert _names(answer.json()[str(printer.id)]) == ARCHIVE_NAMES

    async def test_the_owner_of_the_archive_is_told_its_names(self, async_client, printing):
        headers, uid = await _user(async_client, "names_own", ["printers:read", "archives:read_own"])
        printer, _archive = await printing(owner=uid)

        answer = await async_client.get(f"/api/v1/printers/{printer.id}/status", headers=headers)

        assert _names(answer.json()) == ARCHIVE_NAMES

    async def test_a_reader_of_own_archives_is_told_no_name_of_anothers_print(self, async_client, printing):
        headers, _ = await _user(async_client, "names_other", ["printers:read", "archives:read_own"])
        _owner_headers, owner = await _user(async_client, "names_owner", ["archives:read_own"])
        printer, _archive = await printing(owner=owner)

        answer = await async_client.get(f"/api/v1/printers/{printer.id}/status", headers=headers)

        assert answer.status_code == 200, answer.text
        assert _names(answer.json()) == NO_NAMES

    async def test_a_caller_with_no_archive_right_is_told_no_name(self, async_client, printing):
        headers, _ = await _user(async_client, "names_none", ["printers:read"])
        printer, _archive = await printing(owner=None)

        answer = await async_client.get(f"/api/v1/printers/{printer.id}/status", headers=headers)

        assert answer.status_code == 200, answer.text
        assert _names(answer.json()) == NO_NAMES

    async def test_a_print_with_no_bound_run_is_not_named_by_the_printer(self, async_client, printing):
        printer, _archive = await printing(owner=None, bind=False)

        answer = await async_client.get(f"/api/v1/printers/{printer.id}/status", headers=await _headers())

        assert _names(answer.json()) == NO_NAMES

    async def test_an_archive_of_another_run_than_the_bound_one_names_nothing(self, async_client, printing):
        printer, _archive = await printing(owner=None, identity="another-run")

        answer = await async_client.get(f"/api/v1/printers/{printer.id}/status", headers=await _headers())

        assert _names(answer.json()) == NO_NAMES


@pytest.mark.asyncio
@pytest.mark.integration
class TestTheRestAnswerAndThePushAgree:
    """For every viewer, what the REST answer names is what the push the page merges over it names."""

    @pytest.mark.parametrize(
        ("permissions", "owns"),
        [
            (["printers:read", "archives:read_all"], False),
            (["printers:read", "archives:read_own"], True),
            (["printers:read", "archives:read_own"], False),
            (["printers:read"], False),
        ],
    )
    async def test_the_same_names_for_the_same_viewer(self, async_client, printing, permissions, owns):
        username = f"agree_{len(permissions)}_{int(owns)}"
        headers, uid = await _user(async_client, username, permissions)
        _other, stranger = await _user(async_client, f"{username}_x", ["archives:read_own"])
        printer, archive = await printing(owner=uid if owns else stranger)

        rest = (await async_client.get(f"/api/v1/printers/{printer.id}/status", headers=headers)).json()

        event = live_projection.PreparedEvent(
            {"type": "printer_status", "printer_id": printer.id, "data": {"current_print": SENT, "subtask_name": SENT}}
        )
        event.run_archive, event.run_identity = archive.id, archive.recovery_identity
        event.rows = {
            ("archive", archive.id): {
                "id": archive.id,
                "recovery_identity": archive.recovery_identity,
                "created_by_id": archive.created_by_id,
                "printer_id": printer.id,
                "deleted_at": None,
                "print_name": archive.print_name,
                "filename": archive.filename,
            }
        }
        pushed = live_projection.shape(event, Entitlements(frozenset(permissions), None, uid, "account"))["data"]

        assert _names(rest) == _names(pushed)
