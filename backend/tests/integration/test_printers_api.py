"""Integration tests for Printers API endpoints.

Tests the full request/response cycle for /api/v1/printers/ endpoints.
"""

from unittest.mock import AsyncMock, MagicMock, patch as _orig_patch

import pytest
from httpx import AsyncClient

from backend.tests.auth_helpers import bind_test_key, mint_test_access


class _PrinterManagerPatch:
    """Context manager wrapping patch that auto-adds AsyncMock for ensure_fresh methods."""

    def __init__(self, target, **kwargs):
        self._patcher = _orig_patch(target, **kwargs)
        self._is_pm = "printer_manager" in target

    def __enter__(self):
        mock = self._patcher.__enter__()
        if self._is_pm:
            mock.ensure_fresh_connection = AsyncMock(return_value=True)
            mock.ensure_fresh_connection_for_printer = AsyncMock(return_value=True)
        return mock

    def __exit__(self, *args):
        return self._patcher.__exit__(*args)


patch = _PrinterManagerPatch  # noqa: E811


class TestPrintersAPI:
    """Integration tests for /api/v1/printers/ endpoints."""

    @pytest.fixture(autouse=True)
    def _mock_connection_probe(self):
        """Add-Printer now probes MQTT connectivity before persisting (the
        empty-card fix). Default the probe to success so the existing create
        tests exercise the create flow; the probe-failure path is tested
        explicitly below."""
        with (
            _orig_patch(
                "backend.app.api.routes.printers.printer_manager.test_connection",
                new=AsyncMock(return_value={"success": True, "state": "IDLE", "model": "X1C"}),
            ),
            # A created printer's address is unreachable: do not wait out the real connect confirmation.
            _orig_patch("backend.app.services.printer_manager.CONNECT_CONFIRM_SECONDS", 0.2),
        ):
            yield

    # ========================================================================
    # List endpoints
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_list_printers_empty(self, async_client: AsyncClient):
        """Verify empty list is returned when no printers exist."""
        response = await async_client.get("/api/v1/printers/")

        assert response.status_code == 200
        assert response.json() == []

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_list_printers_with_data(self, async_client: AsyncClient, printer_factory, db_session):
        """Verify list returns existing printers."""
        await printer_factory(name="Test Printer")

        response = await async_client.get("/api/v1/printers/")

        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        assert any(p["name"] == "Test Printer" for p in data)

    # ========================================================================
    # Create endpoints
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_printer(self, async_client: AsyncClient):
        """Verify printer can be created."""
        data = {
            "name": "New Printer",
            "serial_number": "00M09A111111111",
            "ip_address": "192.168.1.100",
            "access_code": "12345678",
            "is_active": True,
            "model": "X1C",
        }

        response = await async_client.post("/api/v1/printers/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["name"] == "New Printer"
        assert result["serial_number"] == "00M09A111111111"
        assert result["model"] == "X1C"

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize(("sent", "stored"), [({}, True), ({"auto_distribute_eligible": False}, False)])
    async def test_a_new_printer_is_kept_out_of_autoqueue_before_it_connects(
        self, async_client: AsyncClient, db_session, sent, stored
    ):
        """The answer of the Add form is on the queue by the time the printer connects, so the router has no
        moment to place a job on it."""
        from sqlalchemy import select

        from backend.app.models.printer_queue import PrinterQueue

        seen = []

        async def connect(printer, *_args, **_kwargs):
            seen.append(
                await db_session.scalar(
                    select(PrinterQueue.auto_distribute_eligible).where(PrinterQueue.printer_id == printer.id)
                )
            )
            return True

        data = {"name": "New", "serial_number": "00M09A222222222", "ip_address": "192.0.2.7", "access_code": "12345678"}
        with _orig_patch("backend.app.api.routes.printers.printer_manager.connect_printer", new=connect):
            response = await async_client.post("/api/v1/printers/", json={**data, **sent})

        assert response.status_code == 200, response.text
        assert seen == [stored]
        (queue,) = (await async_client.get("/api/v1/queues/")).json()
        assert queue["auto_distribute_eligible"] is stored

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_printer_with_hostname(self, async_client: AsyncClient):
        """Verify printer can be created with a hostname instead of IP address."""
        data = {
            "name": "DNS Printer",
            "serial_number": "00M09A555555555",
            "ip_address": "printer.local",
            "access_code": "12345678",
            "model": "P1S",
        }

        response = await async_client.post("/api/v1/printers/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["name"] == "DNS Printer"
        assert result["ip_address"] == "printer.local"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_printer_with_fqdn(self, async_client: AsyncClient):
        """Verify printer can be created with a fully qualified domain name."""
        data = {
            "name": "FQDN Printer",
            "serial_number": "00M09A666666666",
            "ip_address": "my-printer.home.lan",
            "access_code": "12345678",
            "model": "X1C",
        }

        response = await async_client.post("/api/v1/printers/", json=data)

        assert response.status_code == 200
        result = response.json()
        assert result["ip_address"] == "my-printer.home.lan"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_printer_invalid_hostname(self, async_client: AsyncClient):
        """Verify invalid hostnames are rejected."""
        data = {
            "name": "Bad Printer",
            "serial_number": "00M09A777777777",
            "ip_address": "-invalid",
            "access_code": "12345678",
        }

        response = await async_client.post("/api/v1/printers/", json=data)

        assert response.status_code == 422

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_printer_duplicate_serial(self, async_client: AsyncClient, printer_factory, db_session):
        """Verify duplicate serial number is rejected."""
        await printer_factory(serial_number="00M09A222222222")

        data = {
            "name": "Duplicate Printer",
            "serial_number": "00M09A222222222",
            "ip_address": "192.168.1.101",
            "access_code": "12345678",
        }

        response = await async_client.post("/api/v1/printers/", json=data)

        # Should fail due to duplicate serial
        assert response.status_code in [400, 409, 422, 500]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_created_printer_defaults_not_archived(self, async_client: AsyncClient):
        """A freshly created printer serializes archived=False / archived_at=None."""
        data = {
            "name": "Arch A",
            "serial_number": "ARCH0001",
            "ip_address": "10.0.0.9",
            "access_code": "12345678",
            "model": "X1C",
        }
        resp = await async_client.post("/api/v1/printers/", json=data)
        assert resp.status_code in (200, 201)
        body = resp.json()
        assert body["archived"] is False
        assert body["archived_at"] is None

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_list_excludes_archived_by_default(self, async_client: AsyncClient, printer_factory, db_session):
        """GET /printers/ hides archived printers unless include_archived=true."""
        await printer_factory(name="Live", serial_number="LIVE01")
        p_arch = await printer_factory(name="Retired", serial_number="ARCH02")
        p_arch.archived = True
        await db_session.commit()

        default = await async_client.get("/api/v1/printers/")
        names = {p["name"] for p in default.json()}
        assert "Live" in names and "Retired" not in names

        incl = await async_client.get("/api/v1/printers/?include_archived=true")
        names_incl = {p["name"] for p in incl.json()}
        assert "Live" in names_incl and "Retired" in names_incl

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_archive_sets_flag_and_cancels_pending(self, async_client: AsyncClient, printer_factory, db_session):
        from sqlalchemy import select

        from backend.app.models.print_queue import PrintQueueItem
        from backend.app.models.printer_queue import PrinterQueue

        p = await printer_factory(name="ToArchive", serial_number="ARCH03")
        queue = PrinterQueue(printer_id=p.id)
        db_session.add(queue)
        await db_session.commit()
        await db_session.refresh(queue)
        db_session.add(PrintQueueItem(queue_id=queue.id, status="pending", position=1))
        db_session.add(PrintQueueItem(queue_id=queue.id, status="pending", position=2))
        await db_session.commit()

        with patch("backend.app.api.routes.printers.printer_manager") as pm:
            pm.is_print_active.return_value = False
            resp = await async_client.post(f"/api/v1/printers/{p.id}/archive")

        assert resp.status_code == 200
        body = resp.json()
        assert body["archived"] is True
        assert body["cancelled_items"] == 2
        pm.disconnect_printer.assert_called_once_with(p.id)
        await db_session.refresh(p)
        assert p.archived is True
        # G03 E3a: the cancelled rows are dated -- the "previous print succeeded" gate orders by the
        # end, and an undated cancel sorted first on PostgreSQL -- and the queue's counter follows.
        rows = (
            await db_session.execute(
                select(PrintQueueItem)
                .where(PrintQueueItem.queue_id == queue.id)
                .execution_options(populate_existing=True)
            )
        ).scalars()
        assert all(row.status == "cancelled" and row.completed_at is not None for row in rows)
        await db_session.refresh(queue)
        assert queue.pending_count == 0

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_archive_blocked_while_printing(self, async_client: AsyncClient, printer_factory, db_session):
        p = await printer_factory(name="Busy", serial_number="ARCH04")
        with patch("backend.app.api.routes.printers.printer_manager") as pm:
            pm.is_print_active.return_value = True
            resp = await async_client.post(f"/api/v1/printers/{p.id}/archive")
        assert resp.status_code == 409
        await db_session.refresh(p)
        assert p.archived is False

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_unarchive_clears_flag_and_reconnects_if_active(
        self, async_client: AsyncClient, printer_factory, db_session
    ):
        p = await printer_factory(name="Back", serial_number="ARCH05")
        p.archived = True
        p.is_active = True
        await db_session.commit()
        with patch("backend.app.api.routes.printers.printer_manager") as pm:
            pm.connect_printer = AsyncMock(return_value=True)
            resp = await async_client.post(f"/api/v1/printers/{p.id}/unarchive")
        assert resp.status_code == 200
        assert resp.json()["archived"] is False
        pm.connect_printer.assert_awaited_once()
        await db_session.refresh(p)
        assert p.archived is False and p.archived_at is None

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_archive_makes_cloud_link_re_ask_what_it_may_publish(
        self, async_client: AsyncClient, printer_factory, db_session, monkeypatch
    ):
        """A ``CloudLinkPrinter`` row survives archiving on purpose — the
        allowlist has no opinion about a printer's lifecycle — so availability
        is filtered on the read side, in ``Uplink.build_snapshot_chunks``. A
        link that is already running holds the set that snapshot produced, and
        nothing about archiving reaches it: the machine is gone from the whole
        app while the portal is still being told about it, until the next
        reconnect.
        """
        from backend.app.services.cloud_link.service import cloud_link_service

        calls = []

        async def spy():
            calls.append(1)

        monkeypatch.setattr(cloud_link_service, "request_snapshot", spy)

        p = await printer_factory(name="ToArchive", serial_number="ARCHCL1")
        with patch("backend.app.api.routes.printers.printer_manager") as pm:
            pm.is_print_active.return_value = False
            resp = await async_client.post(f"/api/v1/printers/{p.id}/archive")

        assert resp.status_code == 200
        assert calls == [1]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_parking_a_printer_makes_cloud_link_re_ask_too(
        self, async_client: AsyncClient, printer_factory, db_session, monkeypatch
    ):
        """Maintenance Mode takes a printer out of "available" exactly as
        archiving does — ``is_active AND NOT archived`` — so it leaves a running
        link publishing it for the same reason."""
        from backend.app.services.cloud_link.service import cloud_link_service

        calls = []

        async def spy():
            calls.append(1)

        monkeypatch.setattr(cloud_link_service, "request_snapshot", spy)

        p = await printer_factory(name="ToPark", serial_number="ARCHCL2")
        with patch("backend.app.api.routes.printers.printer_manager") as pm:
            pm.connect_printer = AsyncMock(return_value=True)
            resp = await async_client.patch(f"/api/v1/printers/{p.id}", json={"is_active": False})

        assert resp.status_code == 200
        assert calls == [1]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_printer_back_from_maintenance_makes_cloud_link_re_ask(
        self, async_client: AsyncClient, printer_factory, db_session, monkeypatch
    ):
        """It is published again only by a snapshot, and nothing else would ask for one."""
        from backend.app.services.cloud_link.service import cloud_link_service

        calls = []

        async def spy():
            calls.append(1)

        monkeypatch.setattr(cloud_link_service, "request_snapshot", spy)

        p = await printer_factory(name="Parked", serial_number="ARCHCL6", is_active=False)
        with patch("backend.app.api.routes.printers.printer_manager") as pm:
            pm.connect_printer = AsyncMock(return_value=True)
            resp = await async_client.patch(f"/api/v1/printers/{p.id}", json={"is_active": True})

        assert resp.status_code == 200
        assert calls == [1]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_an_edit_that_does_not_change_availability_asks_for_nothing(
        self, async_client: AsyncClient, printer_factory, db_session, monkeypatch
    ):
        """Renaming a printer is not an availability change. The snapshot costs
        a round trip to the portal and re-reads the publish set, so firing it on
        every PATCH would make a settings page a source of uplink traffic."""
        from backend.app.services.cloud_link.service import cloud_link_service

        calls = []

        async def spy():
            calls.append(1)

        monkeypatch.setattr(cloud_link_service, "request_snapshot", spy)

        p = await printer_factory(name="Untouched", serial_number="ARCHCL3")
        resp = await async_client.patch(f"/api/v1/printers/{p.id}", json={"name": "Renamed"})

        assert resp.status_code == 200
        assert calls == []

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_cloud_link_that_cannot_be_told_does_not_fail_the_archive(
        self, async_client: AsyncClient, printer_factory, db_session, monkeypatch
    ):
        """The archive is COMMITTED before the portal is told anything.

        With a live link `request_snapshot` opens a fresh session to re-read the
        publish set, so a database that is busy at that moment would raise
        AFTER the commit and turn a completed archive into a 500. The user
        reads that as "it did not work", retries, and the retry acts on a
        printer that is already archived. The portal being told a pump cycle
        late is the cheaper failure by a wide margin.
        """
        from backend.app.services.cloud_link.service import cloud_link_service

        async def refuses():
            raise RuntimeError("database is locked")

        monkeypatch.setattr(cloud_link_service, "request_snapshot", refuses)

        p = await printer_factory(name="StillArchives", serial_number="ARCHCL4")
        with patch("backend.app.api.routes.printers.printer_manager") as pm:
            pm.is_print_active.return_value = False
            resp = await async_client.post(f"/api/v1/printers/{p.id}/archive")

        assert resp.status_code == 200, resp.text
        assert resp.json()["archived"] is True
        await db_session.refresh(p)
        assert p.archived is True, "the commit stands whatever the portal heard"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_cloud_link_that_cannot_be_told_does_not_fail_the_park(
        self, async_client: AsyncClient, printer_factory, db_session, monkeypatch
    ):
        """The same trap on the PATCH path — same commit-then-notify order."""
        from backend.app.services.cloud_link.service import cloud_link_service

        async def refuses():
            raise RuntimeError("database is locked")

        monkeypatch.setattr(cloud_link_service, "request_snapshot", refuses)

        p = await printer_factory(name="StillParks", serial_number="ARCHCL5")
        with patch("backend.app.api.routes.printers.printer_manager") as pm:
            pm.connect_printer = AsyncMock(return_value=True)
            resp = await async_client.patch(f"/api/v1/printers/{p.id}", json={"is_active": False})

        assert resp.status_code == 200, resp.text
        await db_session.refresh(p)
        assert p.is_active is False

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_readd_archived_serial_hints_unarchive(self, async_client: AsyncClient, printer_factory, db_session):
        """Re-adding a printer whose serial matches an archived one returns a
        409 pointing at unarchive rather than a generic duplicate error."""
        p = await printer_factory(name="Old", serial_number="DUP999")
        p.archived = True
        await db_session.commit()
        data = {
            "name": "New",
            "serial_number": "DUP999",
            "ip_address": "10.0.0.5",
            "access_code": "12345678",
            "model": "X1C",
        }
        resp = await async_client.post("/api/v1/printers/", json=data)
        assert resp.status_code == 409
        assert "archiv" in resp.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_active_printer_rejected_when_probe_fails(self, async_client: AsyncClient):
        """A failed MQTT probe (mistyped access code / wrong IP) returns 400 and
        does NOT persist the printer — no empty card on the dashboard."""
        data = {
            "name": "Unreachable",
            "serial_number": "00M09A333333333",
            "ip_address": "192.168.1.199",
            "access_code": "00000000",
            "is_active": True,
            "model": "X1C",
        }
        with _orig_patch(
            "backend.app.api.routes.printers.printer_manager.test_connection",
            new=AsyncMock(return_value={"success": False}),
        ):
            response = await async_client.post("/api/v1/printers/", json=data)
        assert response.status_code == 400

        # The row must not have been written.
        listing = await async_client.get("/api/v1/printers/")
        serials = [p["serial_number"] for p in listing.json()]
        assert "00M09A333333333" not in serials

    # ========================================================================
    # Get single endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_printer(self, async_client: AsyncClient, printer_factory, db_session):
        """Verify single printer can be retrieved."""
        printer = await printer_factory(name="Get Test Printer")

        response = await async_client.get(f"/api/v1/printers/{printer.id}")

        assert response.status_code == 200
        result = response.json()
        assert result["id"] == printer.id
        assert result["name"] == "Get Test Printer"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_printer_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.get("/api/v1/printers/9999")

        assert response.status_code == 404

    # ========================================================================
    # Update endpoints
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_printer_name(self, async_client: AsyncClient, printer_factory, db_session, monkeypatch):
        """Verify printer name can be updated."""
        printer = await printer_factory(name="Original Name")
        from backend.app.api.routes.printers import printer_manager
        from backend.app.services.printer_manager import PrinterInfo

        monkeypatch.setitem(
            printer_manager._printer_info,
            printer.id,
            PrinterInfo("Original Name", printer.serial_number),
        )

        response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"name": "Updated Name"})

        assert response.status_code == 200
        assert response.json()["name"] == "Updated Name"
        assert printer_manager.get_printer(printer.id).name == "Updated Name"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_printer_active_status(self, async_client: AsyncClient, printer_factory, db_session):
        """Verify printer active status can be updated."""
        printer = await printer_factory(is_active=True)

        response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"is_active": False})

        assert response.status_code == 200
        assert response.json()["is_active"] is False

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_archiving_cannot_be_switched_off(self, async_client: AsyncClient, printer_factory, db_session):
        """The archive is the print log: there is no per-printer "auto-archive" switch.

        ``auto_archive`` is an upstream leftover column; the API neither accepts nor
        reports it, so a client that still sends it changes nothing.
        """
        printer = await printer_factory(auto_archive=True)

        response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"auto_archive": False})

        assert response.status_code == 200
        assert "auto_archive" not in response.json()
        await db_session.refresh(printer)
        assert printer.auto_archive is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_new_printer_cannot_be_created_without_archiving(self, async_client: AsyncClient, db_session):
        from sqlalchemy import select

        from backend.app.models.printer import Printer

        response = await async_client.post(
            "/api/v1/printers/",
            json={
                "name": "No Archive",
                "serial_number": "00M09A777777777",
                "ip_address": "192.168.1.177",
                "access_code": "12345678",
                "auto_archive": False,
            },
        )

        assert response.status_code == 200, response.text
        assert "auto_archive" not in response.json()
        row = (await db_session.execute(select(Printer).where(Printer.id == response.json()["id"]))).scalar_one()
        assert row.auto_archive is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_printer_camera_light_auto(self, async_client: AsyncClient, printer_factory):
        """The per-printer answer is one of three words; anything else is refused (services/camera_light)."""
        printer = await printer_factory()
        assert (await async_client.get(f"/api/v1/printers/{printer.id}")).json()["camera_light_auto"] == "inherit"

        response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"camera_light_auto": "off"})
        assert response.status_code == 200
        assert response.json()["camera_light_auto"] == "off"

        refused = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"camera_light_auto": "maybe"})
        assert refused.status_code == 422

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_nonexistent_printer(self, async_client: AsyncClient):
        """Verify updating non-existent printer returns 404."""
        response = await async_client.patch("/api/v1/printers/9999", json={"name": "New Name"})

        assert response.status_code == 404

    # ========================================================================
    # Delete endpoints
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_delete_printer(self, async_client: AsyncClient, printer_factory, db_session):
        """Verify printer can be deleted."""
        printer = await printer_factory()
        printer_id = printer.id

        response = await async_client.delete(f"/api/v1/printers/{printer_id}")

        assert response.status_code == 200

        # Verify deleted
        response = await async_client.get(f"/api/v1/printers/{printer_id}")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_delete_printer_removes_it_from_home_assistant_discovery(
        self, async_client: AsyncClient, printer_factory
    ):
        """The relay is told, so the printer's retained discovery configs are cleared (upstream #3724)."""
        from backend.app.services.mqtt_relay import mqtt_relay

        printer = await printer_factory()
        serial = printer.serial_number

        with (
            _orig_patch.object(mqtt_relay, "forget_printer", MagicMock(return_value=["t"])) as forget,
            _orig_patch.object(mqtt_relay, "clear_forgotten", AsyncMock()) as clear,
        ):
            response = await async_client.delete(f"/api/v1/printers/{printer.id}")

        assert response.status_code == 200
        forget.assert_called_once_with(serial)
        clear.assert_awaited_once_with(["t"])

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_delete_printer_syncs_the_virtual_printers_before_waiting_on_home_assistant(
        self, async_client: AsyncClient, printer_factory
    ):
        """The Home Assistant clear waits for the broker: it comes last (upstream #3724)."""
        from backend.app.services.mqtt_relay import mqtt_relay
        from backend.app.services.virtual_printer import virtual_printer_manager

        printer = await printer_factory()
        order: list[str] = []

        async def synced():
            order.append("virtual printers")

        def forgotten(_serial):
            order.append("forget")
            return []

        async def cleared(_topics):
            order.append("clear")

        with (
            _orig_patch.object(virtual_printer_manager, "sync_from_db", synced),
            _orig_patch.object(mqtt_relay, "forget_printer", forgotten),
            _orig_patch.object(mqtt_relay, "clear_forgotten", cleared),
        ):
            response = await async_client.delete(f"/api/v1/printers/{printer.id}")

        assert response.status_code == 200
        # Forgotten before the first await, so a request cut short never has it announced again.
        assert order == ["forget", "virtual printers", "clear"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_rename_reaches_the_name_the_status_callbacks_publish(
        self, async_client: AsyncClient, printer_factory
    ):
        """MQTT and Home Assistant discovery read the cached name (upstream #3724)."""
        from backend.app.services.printer_manager import PrinterInfo, printer_manager

        printer = await printer_factory(name="Old name")
        printer_manager._printer_info[printer.id] = PrinterInfo(printer.name, printer.serial_number)
        try:
            response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"name": "New name"})

            assert response.status_code == 200
            assert printer_manager.get_printer(printer.id).name == "New name"
        finally:
            printer_manager._printer_info.pop(printer.id, None)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_delete_nonexistent_printer(self, async_client: AsyncClient):
        """Verify deleting non-existent printer returns 404."""
        response = await async_client.delete("/api/v1/printers/9999")

        assert response.status_code == 404

    # ========================================================================
    # Status endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_printer_status(
        self, async_client: AsyncClient, printer_factory, mock_printer_manager, db_session
    ):
        """Verify printer status can be retrieved."""
        printer = await printer_factory()

        response = await async_client.get(f"/api/v1/printers/{printer.id}/status")

        assert response.status_code == 200
        result = response.json()
        assert "connected" in result
        assert "state" in result

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_printer_status_not_found(self, async_client: AsyncClient):
        """Verify 404 for status of non-existent printer."""
        response = await async_client.get("/api/v1/printers/9999/status")

        assert response.status_code == 404

    # ========================================================================
    # Test connection endpoint
    # ========================================================================


class TestPrinterDataIntegrity:
    """Tests for printer data integrity."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_printer_stores_all_fields(self, async_client: AsyncClient, printer_factory, db_session):
        """Verify printer stores all fields correctly."""
        printer = await printer_factory(
            name="Full Test Printer",
            serial_number="00M09A444444444",
            ip_address="192.168.1.150",
            model="P1S",
            is_active=True,
        )

        response = await async_client.get(f"/api/v1/printers/{printer.id}")

        assert response.status_code == 200
        result = response.json()
        assert result["name"] == "Full Test Printer"
        assert result["serial_number"] == "00M09A444444444"
        assert result["ip_address"] == "192.168.1.150"
        assert result["model"] == "P1S"
        assert result["is_active"] is True
        assert "auto_archive" not in result

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_printer_update_persists(self, async_client: AsyncClient, printer_factory, db_session):
        """CRITICAL: Verify printer updates persist."""
        printer = await printer_factory(name="Original", is_active=True)

        # Update
        await async_client.patch(f"/api/v1/printers/{printer.id}", json={"name": "Updated", "is_active": False})

        # Verify persistence
        response = await async_client.get(f"/api/v1/printers/{printer.id}")
        result = response.json()
        assert result["name"] == "Updated"
        assert result["is_active"] is False

    # ========================================================================
    # Refresh status endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_refresh_status_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.post("/api/v1/printers/99999/refresh-status")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_refresh_status_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify 400 when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.request_status_update.return_value = False

            response = await async_client.post(f"/api/v1/printers/{printer.id}/refresh-status")

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_refresh_status_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful refresh request."""
        printer = await printer_factory(name="Connected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.request_status_update.return_value = True

            response = await async_client.post(f"/api/v1/printers/{printer.id}/refresh-status")

            assert response.status_code == 200
            assert response.json()["status"] == "refresh_requested"
            mock_pm.request_status_update.assert_called_once_with(printer.id)

    # ========================================================================
    # Current print user endpoint (Issue #206)
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_current_print_user_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.get("/api/v1/printers/99999/current-print-user")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_current_print_user_returns_empty_when_no_user(self, async_client: AsyncClient, printer_factory):
        """Verify empty object returned when no user is tracked."""
        printer = await printer_factory(name="Test Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_current_print_user.return_value = None

            response = await async_client.get(f"/api/v1/printers/{printer.id}/current-print-user")

            assert response.status_code == 200
            assert response.json() == {}

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("bound_archive", "recorded_archive", "expected"),
        [
            # The current run's user.
            (7, 7, {"user_id": 42, "username": "testuser", "archive_id": 7}),
            # G03 E-8: a record left by an earlier run, closed outside the live completion, is not
            # the user of the print running now -- and with no run bound there is no current user.
            (7, 6, {}),
            (None, 7, {}),
        ],
    )
    async def test_get_current_print_user_answers_for_the_bound_run(
        self, async_client: AsyncClient, printer_factory, bound_archive, recorded_archive, expected
    ):
        """The card names the user of the run bound now, never the previous run's."""
        from backend.app.services.print_run_binding import PrintRunBinding
        from backend.app.services.printer_manager import printer_manager

        printer = await printer_factory(name="Test Printer")
        bindings = printer_manager.__dict__.setdefault("_print_run_bindings", {})
        if bound_archive is not None:
            bindings[printer.id] = PrintRunBinding(printer_id=printer.id, archive_id=bound_archive)
        printer_manager.set_current_print_user(printer.id, 42, "testuser", archive_id=recorded_archive)
        try:
            response = await async_client.get(f"/api/v1/printers/{printer.id}/current-print-user")
        finally:
            bindings.pop(printer.id, None)
            printer_manager.clear_current_print_user(printer.id)

        assert response.status_code == 200
        assert response.json() == expected


class TestPrintControlAPI:
    """Integration tests for print control endpoints (stop, pause, resume)."""

    # ========================================================================
    # Stop print endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_stop_print_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.post("/api/v1/printers/99999/print/stop")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_stop_print_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/stop")

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_stop_print_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful stop print request."""
        printer = await printer_factory(name="Printing Printer")

        with (
            patch("backend.app.api.routes.printers.printer_manager") as mock_pm,
            patch("backend.app.services.print_control.printer_manager") as control_pm,
            patch("backend.app.services.print_control._mark") as mark,
        ):
            mock_pm.get_client.return_value = MagicMock()
            control_pm.stop_print.return_value = True

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/stop")

            assert response.status_code == 200
            assert response.json()["success"] is True
            control_pm.stop_print.assert_called_once_with(printer.id)
            mark.assert_called_once_with(printer.id, unless_idle=True)

    # ========================================================================
    # Pause print endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_pause_print_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.post("/api/v1/printers/99999/print/pause")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_pause_print_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/pause")

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_pause_print_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful pause print request."""
        printer = await printer_factory(name="Printing Printer")

        mock_client = MagicMock()
        mock_client.pause_print.return_value = True

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/pause")

            assert response.status_code == 200
            assert response.json()["success"] is True
            mock_client.pause_print.assert_called_once()

    # ========================================================================
    # Resume print endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_resume_print_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.post("/api/v1/printers/99999/print/resume")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_resume_print_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/resume")

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_resume_print_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful resume print request."""
        printer = await printer_factory(name="Paused Printer")

        mock_client = MagicMock()
        mock_client.resume_print.return_value = True

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/resume")

            assert response.status_code == 200
            assert response.json()["success"] is True
            mock_client.resume_print.assert_called_once()


class TestAMSRefreshAPI:
    """Integration tests for AMS slot refresh endpoint."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_ams_refresh_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.post("/api/v1/printers/99999/ams/0/slot/0/refresh")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_ams_refresh_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/0/slot/0/refresh")

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_ams_refresh_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful AMS refresh request."""
        printer = await printer_factory(name="Printer with AMS")

        mock_client = MagicMock()
        mock_client.ams_refresh_tray.return_value = (True, "Refreshing AMS 0 tray 1")
        # The route now waits for the printer's verdict on the command it sent.
        mock_client.await_rfid_refresh = AsyncMock(return_value=(True, ""))

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/0/slot/1/refresh")

            assert response.status_code == 200
            result = response.json()
            assert result["success"] is True
            mock_client.ams_refresh_tray.assert_called_once_with(0, 1)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_ams_refresh_filament_loaded(self, async_client: AsyncClient, printer_factory):
        """Verify error when filament is loaded (can't refresh while loaded)."""
        printer = await printer_factory(name="Printer with AMS")

        mock_client = MagicMock()
        mock_client.ams_refresh_tray.return_value = (False, "Please unload filament first")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/0/slot/0/refresh")

            assert response.status_code == 400
            assert "unload" in response.json()["detail"].lower()


class TestConfigureAMSSlotAPI:
    """Integration tests for AMS slot configure endpoint - tray_info_idx resolution."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_configure_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/slots/0/0/configure",
                params={
                    "tray_info_idx": "GFL99",
                    "tray_type": "PLA",
                    "tray_sub_brands": "PLA Basic",
                    "tray_color": "FF0000FF",
                    "nozzle_temp_min": 190,
                    "nozzle_temp_max": 230,
                },
            )

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_configure_with_gf_id_keeps_it(self, async_client: AsyncClient, printer_factory):
        """Standard Bambu GF* filament IDs are sent as-is."""
        printer = await printer_factory(name="H2D")

        mock_client = MagicMock()
        mock_client.ams_set_filament_setting.return_value = True
        mock_client.extrusion_cali_sel.return_value = True
        mock_client.request_status_update.return_value = True

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client
            mock_pm.get_status.return_value = None  # No existing state

            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/slots/2/3/configure",
                params={
                    "tray_info_idx": "GFL05",
                    "tray_type": "PLA",
                    "tray_sub_brands": "PLA Basic",
                    "tray_color": "FFFFFFFF",
                    "nozzle_temp_min": 190,
                    "nozzle_temp_max": 230,
                },
            )

            assert response.status_code == 200
            call_kwargs = mock_client.ams_set_filament_setting.call_args
            assert call_kwargs.kwargs["tray_info_idx"] == "GFL05"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_configure_pfus_sent_directly(self, async_client: AsyncClient, printer_factory):
        """A raw PFUS id degrades to the generic family (spec A §5.2)."""
        printer = await printer_factory(name="H2D")

        mock_client = MagicMock()
        mock_client.ams_set_filament_setting.return_value = True
        mock_client.extrusion_cali_sel.return_value = True
        mock_client.request_status_update.return_value = True

        mock_status = MagicMock()
        mock_status.raw_data = {"ams": {"ams": []}}  # No existing tray data

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client
            mock_pm.get_status.return_value = mock_status

            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/slots/2/3/configure",
                params={
                    "tray_info_idx": "PFUS9ac902733670a9",
                    "tray_type": "PLA",
                    "tray_sub_brands": "Devil Design PLA",
                    "tray_color": "FF0000FF",
                    "nozzle_temp_min": 190,
                    "nozzle_temp_max": 230,
                },
            )

            assert response.status_code == 200
            call_kwargs = mock_client.ams_set_filament_setting.call_args
            # Family model (spec A §5.2): a raw PFUS setting-id is not a valid
            # tray id; unmirrored it degrades to the generic family of the
            # material rather than leaking to the printer.
            assert call_kwargs.kwargs["tray_info_idx"] == "GFL99"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_configure_pfus_takes_priority_over_slot(self, async_client: AsyncClient, printer_factory):
        """Provided PFUS* preset takes priority over slot's existing preset."""
        printer = await printer_factory(name="H2D")

        mock_client = MagicMock()
        mock_client.ams_set_filament_setting.return_value = True
        mock_client.extrusion_cali_sel.return_value = True
        mock_client.request_status_update.return_value = True

        # Simulate slot already configured by slicer with cloud-synced preset
        mock_status = MagicMock()
        mock_status.raw_data = {
            "ams": {
                "ams": [
                    {
                        "id": 2,
                        "tray": [
                            {
                                "id": 3,
                                "tray_info_idx": "P4d64437",
                                "tray_type": "PLA",
                                "tray_color": "FF0000FF",
                            }
                        ],
                    }
                ]
            }
        }

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client
            mock_pm.get_status.return_value = mock_status

            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/slots/2/3/configure",
                params={
                    "tray_info_idx": "PFUS9ac902733670a9",
                    "tray_type": "PLA",
                    "tray_sub_brands": "Devil Design PLA",
                    "tray_color": "FF0000FF",
                    "nozzle_temp_min": 190,
                    "nozzle_temp_max": 230,
                },
            )

            assert response.status_code == 200
            call_kwargs = mock_client.ams_set_filament_setting.call_args
            # Provided preset wins over slot's existing one
            # Family model (spec A §5.2): a raw PFUS setting-id is not a valid
            # tray id; unmirrored it degrades to the generic family of the
            # material rather than leaking to the printer.
            assert call_kwargs.kwargs["tray_info_idx"] == "GFL99"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_configure_pfus_used_regardless_of_slot_material(self, async_client: AsyncClient, printer_factory):
        """Provided PFUS* preset is used even when slot has a different material."""
        printer = await printer_factory(name="H2D")

        mock_client = MagicMock()
        mock_client.ams_set_filament_setting.return_value = True
        mock_client.extrusion_cali_sel.return_value = True
        mock_client.request_status_update.return_value = True

        # Slot currently has PETG but user is configuring PLA
        mock_status = MagicMock()
        mock_status.raw_data = {
            "ams": {
                "ams": [
                    {
                        "id": 2,
                        "tray": [{"id": 3, "tray_info_idx": "GFG99", "tray_type": "PETG", "tray_color": "FFFFFFFF"}],
                    }
                ]
            }
        }

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client
            mock_pm.get_status.return_value = mock_status

            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/slots/2/3/configure",
                params={
                    "tray_info_idx": "PFUS9ac902733670a9",
                    "tray_type": "PLA",
                    "tray_sub_brands": "Devil Design PLA",
                    "tray_color": "FF0000FF",
                    "nozzle_temp_min": 190,
                    "nozzle_temp_max": 230,
                },
            )

            assert response.status_code == 200
            call_kwargs = mock_client.ams_set_filament_setting.call_args
            # Provided preset wins - slot's material is irrelevant
            # Family model (spec A §5.2): a raw PFUS setting-id is not a valid
            # tray id; unmirrored it degrades to the generic family of the
            # material rather than leaking to the printer.
            assert call_kwargs.kwargs["tray_info_idx"] == "GFL99"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_configure_empty_id_uses_generic(self, async_client: AsyncClient, printer_factory):
        """Empty tray_info_idx (local preset) is replaced with generic."""
        printer = await printer_factory(name="H2D")

        mock_client = MagicMock()
        mock_client.ams_set_filament_setting.return_value = True
        mock_client.extrusion_cali_sel.return_value = True
        mock_client.request_status_update.return_value = True

        mock_status = MagicMock()
        mock_status.raw_data = {"ams": {"ams": []}}

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client
            mock_pm.get_status.return_value = mock_status

            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/slots/2/3/configure",
                params={
                    "tray_info_idx": "",
                    "tray_type": "PETG",
                    "tray_sub_brands": "PETG Basic",
                    "tray_color": "FFFFFFFF",
                    "nozzle_temp_min": 220,
                    "nozzle_temp_max": 260,
                },
            )

            assert response.status_code == 200
            call_kwargs = mock_client.ams_set_filament_setting.call_args
            assert call_kwargs.kwargs["tray_info_idx"] == "GFG99"


class TestSkipObjectsAPI:
    """Integration tests for skip objects endpoints."""

    # ========================================================================
    # Get printable objects endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_objects_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.get("/api/v1/printers/99999/print/objects")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_objects_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.get(f"/api/v1/printers/{printer.id}/print/objects")

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_objects_empty(self, async_client: AsyncClient, printer_factory):
        """Verify empty objects list when no print is active."""
        printer = await printer_factory(name="Idle Printer")

        mock_client = MagicMock()
        mock_client.state.printable_objects = {}
        mock_client.state.skipped_objects = []
        mock_client.state.state = "IDLE"
        mock_client.state.subtask_name = None  # Prevent FTP download attempt

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.get(f"/api/v1/printers/{printer.id}/print/objects")

            assert response.status_code == 200
            result = response.json()
            assert result["objects"] == []
            assert result["total"] == 0
            assert result["skipped_count"] == 0
            assert result["is_printing"] is False

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_objects_with_data(self, async_client: AsyncClient, printer_factory):
        """Verify objects list when print is active."""
        printer = await printer_factory(name="Printing Printer")

        mock_client = MagicMock()
        mock_client.state.printable_objects = {100: "Part A", 200: "Part B", 300: "Part C"}
        mock_client.state.skipped_objects = [200]
        mock_client.state.state = "RUNNING"

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.get(f"/api/v1/printers/{printer.id}/print/objects")

            assert response.status_code == 200
            result = response.json()
            assert result["total"] == 3
            assert result["skipped_count"] == 1
            assert result["is_printing"] is True

            # Check objects have correct structure
            objects_by_id = {obj["id"]: obj for obj in result["objects"]}
            assert objects_by_id[100]["name"] == "Part A"
            assert objects_by_id[100]["skipped"] is False
            assert objects_by_id[200]["name"] == "Part B"
            assert objects_by_id[200]["skipped"] is True
            assert objects_by_id[300]["name"] == "Part C"
            assert objects_by_id[300]["skipped"] is False

    # ========================================================================
    # Skip objects endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_objects_with_positions(self, async_client: AsyncClient, printer_factory):
        """Verify objects list includes position data when available."""
        printer = await printer_factory(name="Printing Printer")

        # New format with position data
        mock_client = MagicMock()
        mock_client.state.printable_objects = {
            100: {"name": "Part A", "x": 50.0, "y": 100.0},
            200: {"name": "Part B", "x": 150.0, "y": 100.0},
        }
        mock_client.state.skipped_objects = []
        mock_client.state.state = "RUNNING"
        # Set explicitly: a MagicMock auto-attribute is truthy, so leaving these
        # off does not simulate "absent" — it hands the route a mock where a
        # bbox and a boolean belong.
        mock_client.state.printable_objects_bbox_all = [0.0, 0.0, 200.0, 200.0]
        mock_client.state.printable_objects_approximate = False

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.get(f"/api/v1/printers/{printer.id}/print/objects")

            assert response.status_code == 200
            result = response.json()
            assert result["total"] == 2

            # Check objects have position data
            objects_by_id = {obj["id"]: obj for obj in result["objects"]}
            assert objects_by_id[100]["name"] == "Part A"
            assert objects_by_id[100]["x"] == 50.0
            assert objects_by_id[100]["y"] == 100.0
            assert objects_by_id[200]["name"] == "Part B"
            assert objects_by_id[200]["x"] == 150.0
            assert objects_by_id[200]["y"] == 100.0

    # ========================================================================
    # Skip objects endpoint
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_skip_objects_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.post("/api/v1/printers/99999/print/skip-objects", json=[100])
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_skip_objects_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/skip-objects", json=[100])

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_skip_objects_empty_list(self, async_client: AsyncClient, printer_factory):
        """Verify error when no object IDs provided."""
        printer = await printer_factory(name="Printing Printer")

        mock_client = MagicMock()
        mock_client.state.printable_objects = {100: "Part A"}
        mock_client.state.skipped_objects = []

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/skip-objects", json=[])

            assert response.status_code == 400
            assert "no object" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_skip_objects_invalid_id(self, async_client: AsyncClient, printer_factory):
        """Verify error when object ID doesn't exist."""
        printer = await printer_factory(name="Printing Printer")

        mock_client = MagicMock()
        mock_client.state.printable_objects = {100: "Part A"}
        mock_client.state.skipped_objects = []

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/skip-objects", json=[999])

            assert response.status_code == 400
            assert "invalid" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_skip_objects_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful skip objects request."""
        printer = await printer_factory(name="Printing Printer")

        mock_client = MagicMock()
        mock_client.state.printable_objects = {100: "Part A", 200: "Part B"}
        mock_client.state.skipped_objects = []
        mock_client.skip_objects.return_value = True

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/skip-objects", json=[100])

            assert response.status_code == 200
            result = response.json()
            assert result["success"] is True
            assert 100 in result["skipped_objects"]
            mock_client.skip_objects.assert_called_once_with([100])

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_skip_objects_multiple(self, async_client: AsyncClient, printer_factory):
        """Verify skipping multiple objects at once."""
        printer = await printer_factory(name="Printing Printer")

        mock_client = MagicMock()
        mock_client.state.printable_objects = {100: "Part A", 200: "Part B", 300: "Part C"}
        mock_client.state.skipped_objects = []
        mock_client.skip_objects.return_value = True

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/print/skip-objects", json=[100, 200])

            assert response.status_code == 200
            result = response.json()
            assert result["success"] is True
            assert 100 in result["skipped_objects"]
            assert 200 in result["skipped_objects"]
            mock_client.skip_objects.assert_called_once_with([100, 200])


class TestChamberLightAPI:
    """Integration tests for chamber light control endpoint."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_chamber_light_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.post("/api/v1/printers/99999/chamber-light?on=true")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_chamber_light_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.post(f"/api/v1/printers/{printer.id}/chamber-light?on=true")

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_chamber_light_on_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful chamber light on request."""
        printer = await printer_factory(name="Test Printer")

        mock_client = MagicMock()
        mock_client.set_chamber_light.return_value = True

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/chamber-light?on=true")

            assert response.status_code == 200
            result = response.json()
            assert result["success"] is True
            assert "on" in result["message"].lower()
            mock_client.set_chamber_light.assert_called_once_with(True)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_chamber_light_off_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful chamber light off request."""
        printer = await printer_factory(name="Test Printer")

        mock_client = MagicMock()
        mock_client.set_chamber_light.return_value = True

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/chamber-light?on=false")

            assert response.status_code == 200
            result = response.json()
            assert result["success"] is True
            assert "off" in result["message"].lower()
            mock_client.set_chamber_light.assert_called_once_with(False)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_chamber_light_failure(self, async_client: AsyncClient, printer_factory):
        """Verify error handling when chamber light control fails."""
        printer = await printer_factory(name="Test Printer")

        mock_client = MagicMock()
        mock_client.set_chamber_light.return_value = False

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/chamber-light?on=true")

            assert response.status_code == 500
            assert "failed" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("sent, still_ours", [(True, False), (False, True)])
    async def test_the_light_button_takes_the_light_from_the_camera_lease(
        self, async_client: AsyncClient, printer_factory, sent, still_ours
    ):
        """A light the camera lease lit is switched off after its grace. "On" from the API changes nothing on
        the printer — no report ends the lease's ownership — so the route says it: the light is the
        operator's from here. A command that was never sent changes nobody's ownership."""
        from backend.app.services import camera_light

        printer = await printer_factory(name="Test Printer")
        mock_client = MagicMock()
        mock_client.set_chamber_light.return_value = sent
        camera_light._lights[printer.id] = camera_light._PrinterLight(refcount=1, owned=True)
        try:
            with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
                mock_pm.get_client.return_value = mock_client
                mock_pm.ensure_fresh_connection_for_printer = AsyncMock(return_value=True)
                response = await async_client.post(f"/api/v1/printers/{printer.id}/chamber-light?on=true")
            assert response.status_code == (200 if sent else 500)
            assert camera_light._lights[printer.id].owned is still_ours
        finally:
            camera_light._lights.pop(printer.id, None)


class TestClearHMSErrorsAPI:
    """Integration tests for clear HMS errors endpoint."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_clear_hms_errors_not_found(self, async_client: AsyncClient):
        """Verify 404 for non-existent printer."""
        response = await async_client.post("/api/v1/printers/99999/hms/clear")
        assert response.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_clear_hms_errors_not_connected(self, async_client: AsyncClient, printer_factory):
        """Verify error when printer is not connected."""
        printer = await printer_factory(name="Disconnected Printer")

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = None

            response = await async_client.post(f"/api/v1/printers/{printer.id}/hms/clear")

            assert response.status_code == 400
            assert "not connected" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_clear_hms_errors_success(self, async_client: AsyncClient, printer_factory):
        """Verify successful clear HMS errors request."""
        printer = await printer_factory(name="Test Printer")

        mock_client = MagicMock()
        mock_client.clear_hms_errors.return_value = True

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/hms/clear")

            assert response.status_code == 200
            result = response.json()
            assert result["success"] is True
            assert "cleared" in result["message"].lower()
            mock_client.clear_hms_errors.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_clear_hms_errors_failure(self, async_client: AsyncClient, printer_factory):
        """Verify error handling when clear HMS errors fails."""
        printer = await printer_factory(name="Test Printer")

        mock_client = MagicMock()
        mock_client.clear_hms_errors.return_value = False

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = mock_client

            response = await async_client.post(f"/api/v1/printers/{printer.id}/hms/clear")

            assert response.status_code == 500
            assert "failed" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_printer_status_includes_fila_switch_when_installed(
        self, async_client: AsyncClient, printer_factory
    ):
        """When the FTS accessory is installed, the status response must include
        the fila_switch object with the routing arrays. Upstream Bambuddy #1162.

        The accessory is detected from print.device.fila_switch in MQTT;
        we feed a PrinterState with FilaSwitchState(installed=True, ...) and
        confirm it survives the schema serialization round-trip.
        """
        from backend.app.services.bambu_mqtt import FilaSwitchState, PrinterState

        printer = await printer_factory()

        state = PrinterState()
        state.connected = True
        state.state = "IDLE"
        state.fila_switch = FilaSwitchState(
            installed=True,
            in_slots=[-1, 2],
            out_extruders=[0, 1],
            stat=0,
            info=2,
        )

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_status = MagicMock(return_value=state)
            mock_pm.is_awaiting_plate_clear = MagicMock(return_value=False)

            response = await async_client.get(f"/api/v1/printers/{printer.id}/status")

        assert response.status_code == 200
        result = response.json()
        assert result["fila_switch"] is not None
        assert result["fila_switch"]["installed"] is True
        assert result["fila_switch"]["in_slots"] == [-1, 2]
        assert result["fila_switch"]["out_extruders"] == [0, 1]
        assert result["fila_switch"]["stat"] == 0
        assert result["fila_switch"]["info"] == 2

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_printer_status_omits_fila_switch_when_not_installed(
        self, async_client: AsyncClient, printer_factory
    ):
        """Without the FTS accessory, fila_switch must be null so the frontend
        keeps applying the per-extruder filter on regular dual-nozzle printers."""
        from backend.app.services.bambu_mqtt import PrinterState

        printer = await printer_factory()

        state = PrinterState()
        state.connected = True
        state.state = "IDLE"
        # default fila_switch — installed = False

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_status = MagicMock(return_value=state)
            mock_pm.is_awaiting_plate_clear = MagicMock(return_value=False)

            response = await async_client.get(f"/api/v1/printers/{printer.id}/status")

        assert response.status_code == 200
        result = response.json()
        assert result["fila_switch"] is None


class TestPrinterAccessCodeVisibility:
    """access_code (the printer's MQTT credential) must only reach callers holding
    PRINTERS_UPDATE (Admin / Operator JWTs). Viewers and read-scoped API keys pass
    PRINTERS_READ but must get the field redacted — otherwise a read-only caller
    could talk to the printer's MQTT directly and bypass RBAC (upstream
    8283b175 / 9a432f00)."""

    @pytest.fixture
    async def rbac_tokens(self, async_client: AsyncClient):
        """Mint operator (holds PRINTERS_UPDATE) + viewer (read-only) JWTs using
        the pre-seeded admin + default groups."""
        from backend.app.core.auth import create_access_token

        admin_token = await mint_test_access(username="test_admin")

        groups = (
            await async_client.get(
                "/api/v1/groups/",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
        ).json()
        operators_group = next(g for g in groups if g["name"] == "Operators")
        viewers_group = next(g for g in groups if g["name"] == "Viewers")

        await async_client.post(
            "/api/v1/users/",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={
                "username": "secret_operator",
                "password": "OperatorPass123!",
                "group_ids": [operators_group["id"]],
            },
        )
        operator_token = (
            await async_client.post(
                "/api/v1/auth/login",
                json={"username": "secret_operator", "password": "OperatorPass123!"},
            )
        ).json()["access_token"]

        await async_client.post(
            "/api/v1/users/",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={
                "username": "secret_viewer",
                "password": "ViewerPass123!",
                "group_ids": [viewers_group["id"]],
            },
        )
        viewer_token = (
            await async_client.post(
                "/api/v1/auth/login",
                json={"username": "secret_viewer", "password": "ViewerPass123!"},
            )
        ).json()["access_token"]

        return {
            "admin_token": admin_token,
            "operator_token": operator_token,
            "viewer_token": viewer_token,
        }

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_admin_sees_access_code(self, async_client: AsyncClient, rbac_tokens, printer_factory, db_session):
        """Admin (PRINTERS_UPDATE via Administrators) sees access_code on list + detail."""
        printer = await printer_factory(name="Secret Printer", access_code="SECRET-CODE")
        headers = {"Authorization": f"Bearer {rbac_tokens['admin_token']}"}

        listing = await async_client.get("/api/v1/printers/", headers=headers)
        assert listing.status_code == 200
        row = next(p for p in listing.json() if p["id"] == printer.id)
        assert row["access_code"] == "SECRET-CODE"

        detail = await async_client.get(f"/api/v1/printers/{printer.id}", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["access_code"] == "SECRET-CODE"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_operator_sees_access_code(self, async_client: AsyncClient, rbac_tokens, printer_factory, db_session):
        """Operator holds PRINTERS_UPDATE, so access_code is present on list + detail."""
        printer = await printer_factory(name="Secret Printer", access_code="SECRET-CODE")
        headers = {"Authorization": f"Bearer {rbac_tokens['operator_token']}"}

        listing = await async_client.get("/api/v1/printers/", headers=headers)
        assert listing.status_code == 200
        row = next(p for p in listing.json() if p["id"] == printer.id)
        assert row["access_code"] == "SECRET-CODE"

        detail = await async_client.get(f"/api/v1/printers/{printer.id}", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["access_code"] == "SECRET-CODE"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_viewer_cannot_see_access_code(
        self, async_client: AsyncClient, rbac_tokens, printer_factory, db_session
    ):
        """Viewer passes PRINTERS_READ but lacks PRINTERS_UPDATE — access_code must be
        redacted on list + detail, while non-secret fields stay visible."""
        printer = await printer_factory(name="Secret Printer", access_code="SECRET-CODE")
        headers = {"Authorization": f"Bearer {rbac_tokens['viewer_token']}"}

        listing = await async_client.get("/api/v1/printers/", headers=headers)
        assert listing.status_code == 200
        row = next(p for p in listing.json() if p["id"] == printer.id)
        assert row.get("access_code") is None
        # Non-secret fields still reach the viewer.
        assert row["name"] == "Secret Printer"
        assert row["serial_number"] == printer.serial_number

        detail = await async_client.get(f"/api/v1/printers/{printer.id}", headers=headers)
        assert detail.status_code == 200
        body = detail.json()
        assert body.get("access_code") is None
        assert body["name"] == "Secret Printer"
        assert body["serial_number"] == printer.serial_number

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_read_scoped_api_key_cannot_see_access_code(
        self, async_client: AsyncClient, printer_factory, db_session
    ):
        """A read-scoped API key (can_read_status) passes PRINTERS_READ but resolves to
        no user, so it can never hold PRINTERS_UPDATE — access_code must be redacted on
        list + detail. The inherited admin Authorization header is cleared so the request
        is genuinely API-key-only."""
        from backend.app.core.auth import create_access_token, generate_api_key
        from backend.app.core.database import async_session
        from backend.app.models.api_key import APIKey

        printer = await printer_factory(name="Secret Printer", access_code="SECRET-CODE")

        raw_key, key_hash, key_prefix = generate_api_key()
        async with async_session() as db:
            issued_key = APIKey(
                name="read-only-key",
                key_hash=key_hash,
                key_prefix=key_prefix,
                can_read_status=True,
            )
            await bind_test_key(db, issued_key)
            db.add(issued_key)
            await db.commit()

        # Drop the fixture's admin JWT so the request authenticates ONLY via the key.
        del async_client.headers["Authorization"]
        try:
            listing = await async_client.get("/api/v1/printers/", headers={"X-API-Key": raw_key})
            detail = await async_client.get(f"/api/v1/printers/{printer.id}", headers={"X-API-Key": raw_key})
        finally:
            async_client.headers["Authorization"] = (
                f"Bearer {await mint_test_access(db_session, username='test_admin')}"
            )

        assert listing.status_code == 200
        row = next(p for p in listing.json() if p["id"] == printer.id)
        assert row.get("access_code") is None
        assert row["name"] == "Secret Printer"
        assert row["serial_number"] == printer.serial_number

        assert detail.status_code == 200
        body = detail.json()
        assert body.get("access_code") is None
        assert body["name"] == "Secret Printer"


class TestExecuteHMSActionAPI:
    """The /hms/execute-action route decides ack by probing `_last_message_time`
    (bumped on every inbound MQTT push) rather than diffing (gcode_state,
    hms_errors-len). This survives the wrong-plate IGNORE_RESUME re-pause (#1869)
    where both state fields round-trip to their pre-publish values inside the
    ack window even though the firmware fully ack'd.
    """

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_execute_hms_action_success(self, async_client: AsyncClient, printer_factory):
        """200 when the dispatcher returns True AND the printer pushes at least one
        MQTT message into the ack-wait window."""
        printer = await printer_factory(name="Test Printer")

        mock_client = MagicMock()
        mock_client.state.state = "PAUSE"
        mock_client.state.hms_errors = [object()]
        mock_client._last_message_time = 100.0

        def _act(*_a, **_kw):
            # The pushall that follows every command produces a fresh inbound push;
            # the state fields themselves don't have to move (#1869).
            mock_client._last_message_time = 100.5
            return True

        mock_client.execute_hms_action.side_effect = _act

        with (
            patch("backend.app.api.routes.printers.printer_manager") as mock_pm,
            _orig_patch("backend.app.api.routes.printers.HMS_ACTION_ACK_WAIT_SECONDS", 0.01),
        ):
            mock_pm.get_client.return_value = mock_client

            body = {"print_error": "05008051", "action": "IGNORE_RESUME", "job_id": None}
            response = await async_client.post(f"/api/v1/printers/{printer.id}/hms/execute-action", json=body)

            assert response.status_code == 200
            assert response.json()["success"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_execute_hms_action_no_printer_ack_returns_502(self, async_client: AsyncClient, printer_factory):
        """502 when publish succeeded but no MQTT message arrives back within the
        ack-wait window — the firmware-silent-drop failure mode #1830 surfaces."""
        printer = await printer_factory(name="Test Printer")

        mock_client = MagicMock()
        mock_client.state.state = "PAUSE"
        mock_client.state.hms_errors = [object()]
        mock_client._last_message_time = 100.0
        mock_client.execute_hms_action.return_value = True  # publish "succeeded"
        # Crucially: _last_message_time does NOT advance → no inbound push.

        with (
            patch("backend.app.api.routes.printers.printer_manager") as mock_pm,
            _orig_patch("backend.app.api.routes.printers.HMS_ACTION_ACK_WAIT_SECONDS", 0.01),
        ):
            mock_pm.get_client.return_value = mock_client

            body = {"print_error": "05008051", "action": "IGNORE_RESUME", "job_id": None}
            response = await async_client.post(f"/api/v1/printers/{printer.id}/hms/execute-action", json=body)

            assert response.status_code == 502
            assert "acknowledge" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_execute_hms_action_ignore_resume_repauses_within_window_still_acks(
        self, async_client: AsyncClient, printer_factory
    ):
        """200 when the printer ack'd but immediately re-paused with the same fault —
        wrong-plate IGNORE_RESUME (#1869). The old (gcode_state, hms_errors-len) diff
        produced a false 502 because both fields round-tripped inside the ack window.
        Probing `_last_message_time` survives the round-trip."""
        printer = await printer_factory(name="Test Printer")

        mock_client = MagicMock()
        mock_client.state.state = "PAUSE"
        mock_client.state.hms_errors = [object()]
        mock_client._last_message_time = 100.0

        def _act(*_a, **_kw):
            # Ack'd, briefly resumed, re-detected the wrong plate, re-paused. Net diff
            # on state fields is zero, but a fresh status push DID arrive.
            mock_client._last_message_time = 100.4
            mock_client.state.state = "PAUSE"  # round-tripped
            mock_client.state.hms_errors = [object()]  # same length
            return True

        mock_client.execute_hms_action.side_effect = _act

        with (
            patch("backend.app.api.routes.printers.printer_manager") as mock_pm,
            _orig_patch("backend.app.api.routes.printers.HMS_ACTION_ACK_WAIT_SECONDS", 0.01),
        ):
            mock_pm.get_client.return_value = mock_client

            body = {"print_error": "05008051", "action": "IGNORE_RESUME", "job_id": None}
            response = await async_client.post(f"/api/v1/printers/{printer.id}/hms/execute-action", json=body)

            assert response.status_code == 200
            assert response.json()["success"] is True


class TestWLED:
    """N02 — upstream #3124's WLED API cases, ported; ours below them (A1, A12, Review Focus 4)."""

    @pytest.fixture(autouse=True)
    def _mock_connection_probe(self):
        """Add-Printer probes MQTT before persisting; the create case here is about WLED, not the probe."""
        with _orig_patch(
            "backend.app.api.routes.printers.printer_manager.test_connection",
            new=AsyncMock(return_value={"success": True, "state": "IDLE", "model": "X1C"}),
        ):
            yield

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_printer_with_wled_config(self, async_client: AsyncClient):
        from unittest.mock import AsyncMock, patch

        data = {
            "name": "New Printer",
            "serial_number": "00M09A111111111",
            "ip_address": "192.168.1.100",
            "access_code": "12345678",
            "is_active": True,
            "model": "X1C",
            "require_plate_clear": False,
            "wled_config": {"enabled": True, "base_url": "http://wled.local/", "presets": {"printing": 3}},
        }
        with (
            patch("backend.app.api.routes.printers.printer_manager.connect_printer", new=AsyncMock()),
            patch("backend.app.api.routes.printers.wled_manager.configure_printer") as configure,
            patch("backend.app.api.routes.printers.wled_manager.set_require_plate_clear") as flag,
        ):
            response = await async_client.post("/api/v1/printers/", json=data)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["wled_config"]["base_url"] == "http://wled.local"
        assert result["wled_config"]["presets"]["printing"] == 3
        configure.assert_called_once()
        assert configure.call_args.args[0] == result["id"]
        flag.assert_called_once_with(result["id"], False)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_deactivate_printer_requests_wled_offline(self, async_client: AsyncClient, printer_factory):
        from unittest.mock import patch

        printer = await printer_factory(is_active=True)
        with (
            patch("backend.app.api.routes.printers.printer_manager.disconnect_printer") as disconnect,
            patch("backend.app.api.routes.printers.wled_manager.handle_offline") as offline,
        ):
            response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"is_active": False})
        assert response.status_code == 200
        disconnect.assert_called_once_with(printer.id)
        offline.assert_called_once_with(printer.id)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_manual_disconnect_requests_wled_offline_without_status_callback(
        self, async_client: AsyncClient, printer_factory
    ):
        from unittest.mock import patch

        printer = await printer_factory(is_active=True)
        with (
            patch("backend.app.api.routes.printers.printer_manager.disconnect_printer") as disconnect,
            patch("backend.app.api.routes.printers.wled_manager.handle_offline") as offline,
            patch("backend.app.api.routes.printers.printer_manager._on_status_change") as status_callback,
        ):
            response = await async_client.post(f"/api/v1/printers/{printer.id}/disconnect")
        assert response.status_code == 200
        disconnect.assert_called_once_with(printer.id)
        offline.assert_called_once_with(printer.id)
        status_callback.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_archiving_requests_wled_offline(self, async_client: AsyncClient, printer_factory):
        """A12: archiving is our disconnect door and fires no status callback."""
        from unittest.mock import MagicMock, patch

        printer = await printer_factory(is_active=True)
        calls = MagicMock()
        with (
            patch("backend.app.api.routes.printers.printer_manager.disconnect_printer", calls.disconnect),
            patch("backend.app.api.routes.printers.wled_manager.handle_offline", calls.offline),
        ):
            response = await async_client.post(f"/api/v1/printers/{printer.id}/archive")
        assert response.status_code == 200, response.text
        assert [c[0] for c in calls.mock_calls if c[0] in ("disconnect", "offline")] == ["disconnect", "offline"]
        calls.offline.assert_called_once_with(printer.id)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_wled_config_round_trip_and_clear(self, async_client: AsyncClient, printer_factory, db_session):
        from unittest.mock import AsyncMock, patch

        printer = await printer_factory(name="WLED Printer")
        config = {
            "enabled": True,
            "base_url": "http://wled.local/",
            "presets": {"idle": 1, "printing": 3, "finished": 9},
            "finished_timeout_seconds": 120,
        }

        with (
            patch("backend.app.api.routes.printers.printer_manager.disconnect_printer") as disconnect,
            patch("backend.app.api.routes.printers.printer_manager.connect_printer", new=AsyncMock()) as connect,
        ):
            response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"wled_config": config})

        disconnect.assert_not_called()
        connect.assert_not_awaited()

        assert response.status_code == 200
        assert response.json()["wled_config"] == {
            "enabled": True,
            "base_url": "http://wled.local",
            "presets": {
                "idle": 1,
                "prepare": None,
                "printing": 3,
                "paused": None,
                "finished": 9,
                "error": None,
                "queue_waiting": None,
                "filament_problem": None,
                "hms_error": None,
                "offline": None,
            },
            "finished_timeout_seconds": 120,
        }
        assert (await async_client.get(f"/api/v1/printers/{printer.id}")).json()["wled_config"] == response.json()[
            "wled_config"
        ]

        cleared = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"wled_config": None})
        assert cleared.status_code == 200
        assert cleared.json()["wled_config"] is None

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_legacy_wled_url_does_not_break_reads_or_weaken_input_validation(
        self, async_client: AsyncClient, printer_factory, db_session
    ):
        printer = await printer_factory(name="Legacy WLED")
        unsafe_url = "http://169.254.169.254/latest/meta-data"
        printer.wled_config = {"enabled": True, "base_url": unsafe_url, "presets": {"printing": 3}}
        await db_session.commit()

        listed = await async_client.get("/api/v1/printers/")
        assert listed.status_code == 200
        assert next(p for p in listed.json() if p["id"] == printer.id)["wled_config"]["base_url"] == unsafe_url

        detail = await async_client.get(f"/api/v1/printers/{printer.id}")
        assert detail.status_code == 200
        assert detail.json()["wled_config"]["base_url"] == unsafe_url

        rejected = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"wled_config": printer.wled_config})
        assert rejected.status_code == 422

        rejected_create = await async_client.post(
            "/api/v1/printers/",
            json={
                "name": "Unsafe WLED",
                "serial_number": "00M09A999999999",
                "ip_address": "192.168.1.99",
                "access_code": "12345678",
                "wled_config": printer.wled_config,
            },
        )
        assert rejected_create.status_code == 422

        printer.wled_config = {"enabled": True, "base_url": "http://user:secret@wled.local"}
        await db_session.commit()
        redacted = await async_client.get(f"/api/v1/printers/{printer.id}")
        assert redacted.status_code == 200
        assert redacted.json()["wled_config"]["base_url"] == "http://user:[REDACTED]@wled.local"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_load_wled_presets(self, async_client: AsyncClient, printer_factory):
        from unittest.mock import AsyncMock, patch

        printer = await printer_factory(name="WLED Printer")
        with patch(
            "backend.app.api.routes.printers.wled_manager.list_presets",
            new=AsyncMock(return_value=[{"id": 3, "name": "Printing Blue"}]),
        ) as list_presets:
            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/wled/presets",
                json={"base_url": "http://wled.local/"},
            )

        assert response.status_code == 200
        assert response.json() == [{"id": 3, "name": "Printing Blue"}]
        list_presets.assert_awaited_once_with("http://wled.local")

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_load_wled_presets_reports_offline(self, async_client: AsyncClient, printer_factory):
        from unittest.mock import AsyncMock, patch

        import httpx

        printer = await printer_factory(name="Offline WLED")
        with patch(
            "backend.app.api.routes.printers.wled_manager.list_presets",
            new=AsyncMock(side_effect=httpx.ConnectError("offline")),
        ):
            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/wled/presets",
                json={"base_url": "http://wled.local"},
            )

        assert response.status_code == 502
        assert response.json()["detail"] == "Could not load WLED presets"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_wled_connection_and_preset_test(self, async_client: AsyncClient, printer_factory):
        from unittest.mock import AsyncMock, patch

        printer = await printer_factory(name="Test WLED")

        with patch(
            "backend.app.api.routes.printers.wled_manager.get_info",
            new=AsyncMock(return_value={"name": "Kitchen LEDs", "version": "0.15.0"}),
        ) as get_info:
            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/wled/test-connection",
                json={"base_url": "http://wled.local/"},
            )

        assert response.status_code == 200
        assert response.json() == {"name": "Kitchen LEDs", "version": "0.15.0"}
        get_info.assert_awaited_once_with("http://wled.local")

        with patch(
            "backend.app.api.routes.printers.wled_manager.send_preset",
            new=AsyncMock(return_value=True),
        ) as send_preset:
            response = await async_client.post(
                f"/api/v1/printers/{printer.id}/wled/test-preset",
                json={"base_url": "http://wled.local/", "preset_id": 3},
            )

        assert response.status_code == 200
        assert response.json() == {"success": True}
        send_preset.assert_awaited_once_with(printer.id, "http://wled.local", 3)

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_wled_endpoints_need_the_printer(self, async_client: AsyncClient):
        for path, body in (
            ("presets", {"base_url": "http://wled.local"}),
            ("test-connection", {"base_url": "http://wled.local"}),
            ("test-preset", {"base_url": "http://wled.local", "preset_id": 3}),
        ):
            response = await async_client.post(f"/api/v1/printers/999999/wled/{path}", json=body)
            assert response.status_code == 404, path

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_require_plate_clear_reaches_the_manager(self, async_client: AsyncClient, printer_factory):
        """A1: the printer's own flag goes to the manager; nothing is re-applied."""
        from unittest.mock import patch

        printer = await printer_factory()
        with (
            patch("backend.app.api.routes.printers.wled_manager.set_require_plate_clear") as flag,
            patch("backend.app.api.routes.printers.wled_manager.handle_status") as status,
        ):
            response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"require_plate_clear": False})
        assert response.status_code == 200, response.text
        flag.assert_called_once_with(printer.id, False)
        status.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_saving_a_wled_config_carries_the_printers_plate_flag(
        self, async_client: AsyncClient, printer_factory
    ):
        """Acceptance A1-01: a printer the Telegram bot added never passed through the create route, so the manager
        had no plate flag; the WLED tab saves only wled_config. The save hands the flag over before the state is
        applied, so «Awaiting plate clear» shows at once instead of after a restart."""
        from unittest.mock import MagicMock, patch

        printer = await printer_factory(require_plate_clear=True)
        calls = MagicMock()
        config = {"enabled": True, "base_url": "http://wled.local", "presets": {"queue_waiting": 5}}
        with (
            patch("backend.app.api.routes.printers.wled_manager.set_require_plate_clear", calls.flag),
            patch("backend.app.api.routes.printers.wled_manager.handle_status", calls.status),
            patch("backend.app.api.routes.printers.printer_manager.get_status", return_value=MagicMock(name="state")),
        ):
            response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"wled_config": config})
        assert response.status_code == 200, response.text
        calls.flag.assert_called_once_with(printer.id, True)
        assert [c[0] for c in calls.mock_calls if c[0] in ("flag", "status")] == ["flag", "status"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_an_update_without_wled_keys_leaves_the_manager_alone(
        self, async_client: AsyncClient, printer_factory
    ):
        """Review Focus 4: an ordinary edit neither reconfigures, re-applies nor resets WLED."""
        from unittest.mock import patch

        printer = await printer_factory()
        with (
            patch("backend.app.api.routes.printers.wled_manager.configure_printer") as configure,
            patch("backend.app.api.routes.printers.wled_manager.handle_status") as status,
            patch("backend.app.api.routes.printers.wled_manager.set_require_plate_clear") as flag,
            patch("backend.app.api.routes.printers.wled_manager.handle_offline") as offline,
        ):
            response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"name": "Renamed"})
        assert response.status_code == 200, response.text
        configure.assert_not_called()
        status.assert_not_called()
        flag.assert_not_called()
        offline.assert_not_called()
