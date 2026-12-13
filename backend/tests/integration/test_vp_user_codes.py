"""N37: a person's own access code for the virtual printers (upstream #1430, #3602).

Typed into the slicer instead of a virtual printer's code, the code signs the slicer in as that person:
the file and the jobs are theirs, the printer scope (N62) and the filament scope (N52) judge them by
that person, and the one rule (``user_codes.refusal``) is read at the sign-in, again on the session
that writes the upload, before every command the bridge would pass on, and for the Connect slicer page.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.user import User
from backend.app.models.user_notification import UserNotification
from backend.app.models.virtual_printer import VirtualPrinter
from backend.app.services.virtual_printer import user_codes
from backend.app.services.virtual_printer.manager import VirtualPrinterInstance
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

PASSWORD = "UserPass1!"
SENDER_PERMISSIONS = ["library:upload", "library:read_own", "queue:create", "printers:read"]


async def _group(client: AsyncClient, name: str, permissions: list[str], **extra) -> int:
    response = await client.post("/api/v1/groups/", json={"name": name, "permissions": permissions, **extra})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _user(client: AsyncClient, username: str, group_ids: list[int]) -> int:
    response = await client.post(
        "/api/v1/users/", json={"username": username, "password": PASSWORD, "role": "user", "group_ids": group_ids}
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


async def _login(client: AsyncClient, username: str) -> dict[str, str]:
    response = await client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
    token = response.json().get("access_token")
    assert token, response.text
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def people(committing_client):
    senders = await _group(committing_client, "Senders", SENDER_PERMISSIONS)
    files_only = await _group(committing_client, "Files only", ["library:upload", "library:read_own"])
    no_pla = await _group(
        committing_client,
        "No PLA",
        ["library:read_own"],
        restrict_filaments=True,
        filament_rule_mode="block",
        filament_rules=[{"match": "material", "value": "PLA"}],
    )
    return SimpleNamespace(
        sam=await _user(committing_client, "sam", [senders]),
        fay=await _user(committing_client, "fay", [files_only]),
        pat=await _user(committing_client, "pat", [senders, no_pla]),
    )


async def _code(db, user_id: int) -> str:
    return await user_codes.code_for(db, await db.get(User, user_id))


async def _sender(db, user_id: int, mode: str = "print_queue", target: int | None = None):
    sender = await user_codes.sign_in(db, await _code(db, user_id), mode=mode, target_printer_id=target)
    assert sender is not None
    return sender


def _vp(test_engine, tmp_path, mode: str, target: int | None = None) -> VirtualPrinterInstance:
    return VirtualPrinterInstance(
        vp_id=1,
        name="Synthetic",
        mode=mode,
        model="C11",
        access_code="00000000",
        serial_suffix="000000001",
        target_printer_id=target,
        auto_dispatch=True,
        base_dir=tmp_path,
        session_factory=async_sessionmaker(test_engine, expire_on_commit=False),
    )


# --------------------------------------------------------------------------- #
# The sign-in and its one rule
# --------------------------------------------------------------------------- #


class TestTheSignIn:
    async def test_a_code_signs_in_its_person_only_where_the_rule_allows(self, people, db_session):
        code = await _code(db_session, people.sam)
        assert len(code) == 8 and code.isdigit()
        assert await _code(db_session, people.sam) == code  # made once, then kept

        for mode in ("file_manager", "print_queue", "auto_queue"):
            sender = await user_codes.sign_in(db_session, code, mode=mode, target_printer_id=None)
            assert sender is not None and sender.user_id == people.sam
            assert code not in repr(sender)
        # The real printer checks a proxy's sign-in itself.
        assert await user_codes.sign_in(db_session, code, mode="proxy", target_printer_id=None) is None
        assert await user_codes.sign_in(db_session, code[:7], mode="file_manager", target_printer_id=None) is None

        # A person who may only store files may not send to a queue.
        files_only = await _code(db_session, people.fay)
        assert await user_codes.sign_in(db_session, files_only, mode="file_manager", target_printer_id=None)
        assert await user_codes.sign_in(db_session, files_only, mode="print_queue", target_printer_id=None) is None

        await db_session.execute(update(User).where(User.id == people.sam).values(is_active=False))
        await db_session.commit()
        assert await user_codes.sign_in(db_session, code, mode="file_manager", target_printer_id=None) is None

    async def test_a_target_outside_the_persons_printers_refuses_the_sign_in(
        self, people, committing_client, db_session, printer_factory
    ):
        reached = await printer_factory(name="Reached")
        other = await printer_factory(name="Other")
        limited = await _group(
            committing_client, "Only one", SENDER_PERMISSIONS, restrict_printers=True, printer_ids=[reached.id]
        )
        kim = await _user(committing_client, "kim", [limited])

        code = await _code(db_session, kim)
        assert await user_codes.sign_in(db_session, code, mode="print_queue", target_printer_id=reached.id)
        assert await user_codes.sign_in(db_session, code, mode="print_queue", target_printer_id=other.id) is None

    async def test_a_new_code_retires_the_old_one_at_once(self, people, db_session):
        sender = await _sender(db_session, people.sam)
        old = sender.code
        await user_codes.code_for(db_session, await db_session.get(User, people.sam), renew=True)

        assert await user_codes.sign_in(db_session, old, mode="print_queue", target_printer_id=None) is None
        with pytest.raises(user_codes.SenderRefused):
            await user_codes.current_sender(db_session, sender, mode="print_queue", target_printer_id=None)
        await db_session.rollback()

    async def test_a_new_code_is_used_by_nobody_and_no_printer(self, people, db_session, monkeypatch):
        taken = iter("1234567812345678" + "87654321")
        monkeypatch.setattr(user_codes.secrets, "choice", lambda digits: next(taken))
        db_session.add(VirtualPrinter(name="VP", access_code="12345678", serial_suffix="000000009"))
        await db_session.commit()
        assert await user_codes.new_code(db_session) == "87654321"


# --------------------------------------------------------------------------- #
# The upload is the sender's
# --------------------------------------------------------------------------- #


async def _send_file(vp, tmp_path: Path, name: str, content: bytes, sender=None):
    staged = tmp_path / "vp-in" / name
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(content)
    return await vp._save_to_library(staged, "127.0.0.1", sender=sender)


class TestTheFile:
    async def test_the_file_is_the_senders_and_becomes_only_one_of_the_same_owner(
        self, people, db_session, test_engine, tmp_path
    ):
        content = write_routing_3mf(
            tmp_path / "src.gcode.3mf", {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]}
        ).read_bytes()
        vp = _vp(test_engine, tmp_path, "file_manager")
        sam = await _sender(db_session, people.sam, mode="file_manager")
        pat = await _sender(db_session, people.pat, mode="file_manager")

        first = await _send_file(vp, tmp_path, "part.gcode.3mf", content, sender=sam)
        assert first is not None and first.created_by_id == people.sam
        again = await _send_file(vp, tmp_path, "part.gcode.3mf", content, sender=sam)
        assert again.id == first.id  # their own file, sent again
        theirs = await _send_file(vp, tmp_path, "part.gcode.3mf", content, sender=pat)
        assert theirs.id != first.id and theirs.created_by_id == people.pat  # never somebody else's
        shared = await _send_file(vp, tmp_path, "part.gcode.3mf", content)
        assert shared.id not in (first.id, theirs.id) and shared.created_by_id is None  # the VP's code: no person
        assert (await _send_file(vp, tmp_path, "part.gcode.3mf", content)).id == shared.id
        assert not list((tmp_path / "vp-in").iterdir())

    async def test_a_sender_refused_at_the_write_stores_nothing(self, people, db_session, test_engine, tmp_path):
        content = write_routing_3mf(
            tmp_path / "src.gcode.3mf", {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]}
        ).read_bytes()
        vp = _vp(test_engine, tmp_path, "file_manager")
        sam = await _sender(db_session, people.sam, mode="file_manager")
        # Deactivated between the sign-in and the end of the transfer.
        await db_session.execute(update(User).where(User.id == people.sam).values(is_active=False))
        await db_session.commit()
        before = await db_session.scalar(select(func.count()).select_from(LibraryFile))

        assert await _send_file(vp, tmp_path, "part.gcode.3mf", content, sender=sam) is None

        assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == before
        assert not list((tmp_path / "vp-in").iterdir())
        from backend.app.api.routes.library import get_library_files_dir, get_library_thumbnails_dir

        assert not list(get_library_files_dir().iterdir())
        assert not list(get_library_thumbnails_dir().iterdir())


# --------------------------------------------------------------------------- #
# The jobs are the sender's
# --------------------------------------------------------------------------- #


async def _farm(db_session, tmp_path, printer_factory, monkeypatch):
    source, printer, queue, _ = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source.file_metadata = {"sliced_for_model": "P1P", "plates": [{"index": 15}]}
    await db_session.commit()
    return source, printer, queue


async def _notices(db_session, user_id: int) -> list[UserNotification]:
    return list(
        (await db_session.execute(select(UserNotification).where(UserNotification.user_id == user_id))).scalars().all()
    )


class TestTheJobs:
    async def test_a_printer_job_is_the_senders(
        self, people, db_session, test_engine, tmp_path, printer_factory, monkeypatch
    ):
        source, printer, _ = await _farm(db_session, tmp_path, printer_factory, monkeypatch)
        vp = _vp(test_engine, tmp_path, "print_queue", target=printer.id)
        monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
        sam = await _sender(db_session, people.sam, target=printer.id)

        await vp._add_to_print_queue(Path(source.file_path), "127.0.0.1", sender=sam)

        row = (await db_session.execute(select(PrintQueueItem))).scalar_one()
        assert row.created_by_id == people.sam

    async def test_the_virtual_printers_own_code_is_still_no_person(
        self, people, db_session, test_engine, tmp_path, printer_factory, monkeypatch
    ):
        source, printer, _ = await _farm(db_session, tmp_path, printer_factory, monkeypatch)
        vp = _vp(test_engine, tmp_path, "print_queue", target=printer.id)
        monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))

        await vp._add_to_print_queue(Path(source.file_path), "127.0.0.1")

        assert (await db_session.execute(select(PrintQueueItem))).scalar_one().created_by_id is None

    @pytest.mark.parametrize("mode", ["print_queue", "auto_queue"])
    async def test_a_filament_the_sender_may_not_print_queues_nothing_and_tells_them(
        self, people, db_session, test_engine, tmp_path, printer_factory, monkeypatch, mode
    ):
        """Owner, 2026-12-13 (Р1): refused at the door, the file stays theirs, an inbox notice says why."""
        source, printer, _ = await _farm(db_session, tmp_path, printer_factory, monkeypatch)
        vp = _vp(test_engine, tmp_path, mode, target=printer.id)
        monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
        pat = await _sender(db_session, people.pat, mode=mode, target=printer.id)

        add = vp._add_to_print_queue if mode == "print_queue" else vp._add_to_auto_queue
        await add(Path(source.file_path), "127.0.0.1", sender=pat)

        assert await db_session.scalar(select(func.count()).select_from(PrintQueueItem)) == 0
        assert await db_session.scalar(select(func.count()).select_from(AutoQueueItem)) == 0
        notices = await _notices(db_session, people.pat)
        assert [n.event_type for n in notices] == ["vp_upload_not_queued"]
        assert "PLA" in notices[0].message
        assert not await _notices(db_session, people.sam)  # nobody else hears of it

    async def test_an_auto_queue_job_is_the_senders(
        self, people, db_session, test_engine, tmp_path, printer_factory, monkeypatch
    ):
        source, _, _ = await _farm(db_session, tmp_path, printer_factory, monkeypatch)
        vp = _vp(test_engine, tmp_path, "auto_queue")
        monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
        sam = await _sender(db_session, people.sam, mode="auto_queue")

        await vp._add_to_auto_queue(Path(source.file_path), "127.0.0.1", sender=sam)

        assert (await db_session.execute(select(AutoQueueItem))).scalar_one().created_by_id == people.sam

    async def test_a_sender_refused_at_the_publication_queues_nothing(
        self, people, db_session, test_engine, tmp_path, printer_factory, monkeypatch
    ):
        source, printer, _ = await _farm(db_session, tmp_path, printer_factory, monkeypatch)
        vp = _vp(test_engine, tmp_path, "print_queue", target=printer.id)
        monkeypatch.setattr(vp, "_save_to_library", AsyncMock(return_value=source))
        sam = await _sender(db_session, people.sam, target=printer.id)
        await user_codes.code_for(db_session, await db_session.get(User, people.sam), renew=True)

        await vp._add_to_print_queue(Path(source.file_path), "127.0.0.1", sender=sam)

        assert await db_session.scalar(select(func.count()).select_from(PrintQueueItem)) == 0

    async def test_the_queue_is_picked_only_among_the_senders_printers(
        self, people, db_session, test_engine, tmp_path, printer_factory, monkeypatch
    ):
        _, printer, queue = await _farm(db_session, tmp_path, printer_factory, monkeypatch)
        untargeted = _vp(test_engine, tmp_path, "print_queue")
        targeted = _vp(test_engine, tmp_path, "print_queue", target=printer.id)
        for vp in (untargeted, targeted):
            assert (await vp._find_best_queue(db_session, "P1P", None)).id == queue.id
            assert (await vp._find_best_queue(db_session, "P1P", None, scope=frozenset({printer.id}))).id == queue.id
            assert await vp._find_best_queue(db_session, "P1P", None, scope=frozenset()) is None


# --------------------------------------------------------------------------- #
# The bridge's commands
# --------------------------------------------------------------------------- #


def _publish(command: str) -> bytes:
    topic = b"device/01P00A391800001/request"
    body = json.dumps({"print": {"command": command, "sequence_id": "1"}}).encode()
    return len(topic).to_bytes(2, "big") + topic + body


def _server(authorize_control):
    from backend.app.services.virtual_printer.mqtt_server import SimpleMQTTServer

    server = SimpleMQTTServer(
        serial="01P00A391800001",
        access_code="deadbeef",
        cert_path=Path("/tmp/unused.crt"),  # nosec B108
        key_path=Path("/tmp/unused.key"),  # nosec B108
        model="C12",
        authorize_control=authorize_control,
    )
    bridge = MagicMock()
    bridge.is_active = True
    bridge.forward_to_printer = MagicMock(return_value=True)
    server.set_bridge(bridge)
    writer = MagicMock()
    writer.write = MagicMock()
    writer.drain = AsyncMock()
    return server, bridge, writer


class TestTheBridge:
    @pytest.mark.parametrize("may_control", [False, True])
    async def test_a_personal_codes_command_reaches_the_printer_only_with_control(self, may_control):
        authorize = AsyncMock(return_value=may_control)
        server, bridge, writer = _server(authorize)
        server._connection_users[writer] = SimpleNamespace(user_id=7)

        await server._handle_publish(0x30, _publish("stop"), writer, "slicer")

        assert bridge.forward_to_printer.called is may_control
        authorize.assert_awaited_once()

    async def test_the_virtual_printers_own_code_is_passed_on_as_before(self):
        authorize = AsyncMock(return_value=False)
        server, bridge, writer = _server(authorize)

        await server._handle_publish(0x30, _publish("stop"), writer, "slicer")

        bridge.forward_to_printer.assert_called_once()
        authorize.assert_not_awaited()


class TestTheCamera:
    async def test_the_camera_takes_the_codes_of_whoever_may_watch_the_printer_now(
        self, people, committing_client, db_session, printer_factory, test_engine, tmp_path
    ):
        reached = await printer_factory(name="Reached")
        other = await printer_factory(name="Other")
        watchers = await _group(committing_client, "Watchers", ["camera:view", "printers:read"])
        watch_one = await _group(
            committing_client, "Watch one", ["camera:view"], restrict_printers=True, printer_ids=[reached.id]
        )
        wes = await _user(committing_client, "wes", [watchers])
        ona = await _user(committing_client, "ona", [watch_one])
        gone = await _user(committing_client, "gone", [watchers])
        codes = {user_id: await _code(db_session, user_id) for user_id in (people.sam, wes, ona, gone)}
        (await db_session.get(User, gone)).is_active = False
        await db_session.commit()

        # sam sends files but may not watch the camera; gone is disabled; ona reaches one printer.
        assert set(await user_codes.camera_codes(db_session, reached.id)) == {(codes[wes], wes), (codes[ona], ona)}
        assert await user_codes.camera_codes(db_session, other.id) == [(codes[wes], wes)]

        vp = _vp(test_engine, tmp_path, "print_queue", target=reached.id)
        accepted = await vp._camera_accepted_codes("pr1nterCode")
        assert accepted[:2] == [["00000000", None], ["pr1nterCode", None]]
        assert sorted(accepted[2:]) == sorted([[codes[wes], wes], [codes[ona], ona]])


# --------------------------------------------------------------------------- #
# The Connect slicer page
# --------------------------------------------------------------------------- #


class TestTheConnectPage:
    async def test_the_page_lists_what_the_sign_in_admits_and_never_a_vp_code(
        self, people, committing_client, db_session
    ):
        db_session.add_all(
            [
                VirtualPrinter(
                    name="Files", enabled=True, mode="file_manager", access_code="11112222", serial_suffix="000000011"
                ),
                VirtualPrinter(
                    name="Queue", enabled=True, mode="print_queue", access_code="33334444", serial_suffix="000000012"
                ),
                VirtualPrinter(
                    name="Proxy", enabled=True, mode="proxy", access_code="55556666", serial_suffix="000000013"
                ),
                VirtualPrinter(
                    name="Off", enabled=False, mode="file_manager", access_code="77778888", serial_suffix="000000014"
                ),
            ]
        )
        await db_session.commit()
        saved = await committing_client.put(
            "/api/v1/settings/", json={"virtual_printer_connect_instructions": "**VPN** first"}
        )
        assert saved.status_code == 200, saved.text

        fay = await _login(committing_client, "fay")
        response = await committing_client.get("/api/v1/virtual-printers/connect-info", headers=fay)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["instructions"] == "**VPN** first"
        assert [p["name"] for p in body["printers"]] == ["Files"]  # fay may not queue
        for secret in ("11112222", "33334444", "55556666", "77778888"):
            assert secret not in response.text

        sam = await _login(committing_client, "sam")
        listed = (await committing_client.get("/api/v1/virtual-printers/connect-info", headers=sam)).json()
        assert [p["name"] for p in listed["printers"]] == ["Files", "Queue"]

    async def test_only_the_person_reads_and_renews_their_code(self, people, committing_client):
        sam = await _login(committing_client, "sam")
        first = await committing_client.get("/api/v1/virtual-printers/my-access-code", headers=sam)
        assert first.status_code == 200, first.text
        code = first.json()["code"]
        assert (await committing_client.get("/api/v1/virtual-printers/my-access-code", headers=sam)).json() == {
            "code": code
        }
        renewed = await committing_client.post("/api/v1/virtual-printers/my-access-code", headers=sam)
        assert renewed.status_code == 200 and renewed.json()["code"] != code

        key = await committing_client.post("/api/v1/api-keys/", json={"name": "no slicer"})
        assert key.status_code == 200, key.text
        by_key = {"X-API-Key": key.json()["key"]}
        assert (
            await committing_client.get("/api/v1/virtual-printers/my-access-code", headers=by_key)
        ).status_code == 401
        assert (await committing_client.get("/api/v1/virtual-printers/connect-info", headers=by_key)).status_code == 401
        # The certificate is public: every person signed in has it, a key as before (settings:read).
        for cert in ("ca-certificate", "ca-certificate/installer/unix"):
            for caller in (sam, by_key):
                response = await committing_client.get(f"/api/v1/virtual-printers/{cert}", headers=caller)
                assert response.status_code == 200, response.text


# --------------------------------------------------------------------------- #
# m299
# --------------------------------------------------------------------------- #


async def test_the_migration_adds_the_column_and_its_unique_index_once(test_engine):
    from sqlalchemy import text

    from backend.app.migrations import m299_user_slicer_access_code

    async with test_engine.begin() as conn:
        await conn.execute(text("DROP INDEX ix_users_slicer_access_code"))
        await conn.execute(text("ALTER TABLE users DROP COLUMN slicer_access_code"))
        await m299_user_slicer_access_code.upgrade(conn)
        await m299_user_slicer_access_code.upgrade(conn)
        columns = {row[1] for row in (await conn.execute(text("PRAGMA table_info(users)"))).all()}
        indexes = {row[1]: row[2] for row in (await conn.execute(text("PRAGMA index_list(users)"))).all()}
    assert "slicer_access_code" in columns
    assert indexes["ix_users_slicer_access_code"] == 1  # unique: a code names one person
