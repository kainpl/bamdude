"""Integration tests for Virtual Printer API endpoints.

Tests the full request/response cycle for /api/v1/settings/virtual-printer endpoints.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient


class TestVirtualPrinterSettingsAPI:
    """Integration tests for /api/v1/settings/virtual-printer endpoints."""

    # ========================================================================
    # Get settings
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_virtual_printer_settings(self, async_client: AsyncClient):
        """Verify virtual printer settings can be retrieved."""
        response = await async_client.get("/api/v1/settings/virtual-printer")

        assert response.status_code == 200
        result = response.json()
        assert "enabled" in result
        assert "access_code_set" in result
        assert "mode" in result
        assert "status" in result

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_get_settings_has_status(self, async_client: AsyncClient):
        """Verify settings include status details."""
        response = await async_client.get("/api/v1/settings/virtual-printer")

        assert response.status_code == 200
        result = response.json()
        status = result["status"]
        assert "enabled" in status
        assert "running" in status
        assert "mode" in status
        assert "name" in status
        assert "serial" in status
        assert "pending_files" in status

    # ========================================================================
    # Update settings
    # ========================================================================

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize(
        "body",
        [
            {"mode": "file_manager"},
            {"mode": "immediate"},
            {"enabled": True},
            {"enabled": False},
            {"access_code": "12345678"},
            {"model": "X1C"},
            {"target_printer_id": 3},
            {"remote_interface_ip": "192.168.1.10"},
            {"secret_actions": {"access_code": "clear"}},
            {"archive_name_source": "filename", "mode": "proxy"},
        ],
    )
    async def test_settings_of_one_virtual_printer_are_refused_here(self, async_client: AsyncClient, body):
        """This route once configured THE virtual printer; each one has its own route now.

        It went on accepting these fields, stored them where nothing reads them and answered 200 as
        if a virtual printer had changed (upstream Bambuddy b9b62f739). Refused, and nothing stored.
        """
        before = (await async_client.get("/api/v1/settings/virtual-printer")).json()

        response = await async_client.put("/api/v1/settings/virtual-printer", json=body)

        assert response.status_code == 400, response.text
        assert "Virtual Printers page" in response.json()["detail"]
        after = (await async_client.get("/api/v1/settings/virtual-printer")).json()
        assert {k: v for k, v in after.items() if k != "status"} == {k: v for k, v in before.items() if k != "status"}

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_archive_name_source_is_still_set_here(self, async_client: AsyncClient):
        response = await async_client.put("/api/v1/settings/virtual-printer", json={"archive_name_source": "filename"})

        assert response.status_code == 200, response.text
        assert response.json()["archive_name_source"] == "filename"

        bad = await async_client.put("/api/v1/settings/virtual-printer", json={"archive_name_source": "title"})
        assert bad.status_code == 400

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_credentials_in_query_are_still_rejected(self, async_client: AsyncClient):
        response = await async_client.put(
            "/api/v1/settings/virtual-printer?access_code=query-canary", json={"access_code": "12345678"}
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "Credentials must be submitted in the JSON body"
        current = await async_client.get("/api/v1/settings/virtual-printer")
        assert current.json()["access_code_set"] is False


class TestVirtualPrinterAutoDispatchAPI:
    """Integration tests for auto_dispatch on /api/v1/virtual-printers endpoints."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_virtual_printer_auto_dispatch_default(self, async_client: AsyncClient, printer_factory):
        """Verify creating a VP without auto_dispatch defaults to true.

        auto_dispatch=true requires either target_printer_id or auto_queue mode
        in print_queue routing — pick the target-printer path for this case.
        """
        target = await printer_factory(name="TgtDefault")
        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "TestDefaultDispatch",
                "mode": "print_queue",
                "access_code": "12345678",
                "target_printer_id": target.id,
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["auto_dispatch"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_virtual_printer_auto_dispatch_false(self, async_client: AsyncClient):
        """Verify creating a VP with auto_dispatch=false persists correctly.

        auto_dispatch=false → target_printer_id not required (manual gate).
        """
        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "TestManualDispatch",
                "mode": "print_queue",
                "access_code": "12345678",
                "auto_dispatch": False,
            },
        )

        assert response.status_code == 200
        result = response.json()
        assert result["auto_dispatch"] is False

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_virtual_printer_auto_dispatch(self, async_client: AsyncClient, printer_factory):
        """Verify auto_dispatch can be toggled via PUT and persists."""
        target = await printer_factory(name="TgtToggle")
        # Create with auto_dispatch=True (default) — needs a target
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "TestToggleDispatch",
                "mode": "print_queue",
                "access_code": "12345678",
                "target_printer_id": target.id,
            },
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]

        # Update to auto_dispatch=False
        update_resp = await async_client.put(
            f"/api/v1/virtual-printers/{vp_id}",
            json={"auto_dispatch": False},
        )
        assert update_resp.status_code == 200
        assert update_resp.json()["auto_dispatch"] is False

        # Verify it persists by fetching
        get_resp = await async_client.get(f"/api/v1/virtual-printers/{vp_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["auto_dispatch"] is False


class TestVirtualPrinterGcodeInjectionAPI:
    """Integration tests for gcode_injection (#1516) on /api/v1/virtual-printers.

    The toggle applies to BOTH VP dispatch modes (print_queue AND auto_queue) —
    full-parity port of upstream Bambuddy b414af6b.
    """

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_defaults_off(self, async_client: AsyncClient):
        """Creating a VP without gcode_injection defaults to false (opt-in)."""
        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={"name": "InjDefault", "mode": "auto_queue", "access_code": "12345678"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["gcode_injection"] is False

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_round_trip_auto_queue(self, async_client: AsyncClient):
        """gcode_injection toggles via PUT and persists in auto_queue mode."""
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={"name": "InjAutoQueue", "mode": "auto_queue", "access_code": "12345678"},
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]
        assert create_resp.json()["gcode_injection"] is False

        update_resp = await async_client.put(f"/api/v1/virtual-printers/{vp_id}", json={"gcode_injection": True})
        assert update_resp.status_code == 200
        assert update_resp.json()["gcode_injection"] is True

        get_resp = await async_client.get(f"/api/v1/virtual-printers/{vp_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["gcode_injection"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_round_trip_print_queue(self, async_client: AsyncClient):
        """gcode_injection toggles via PUT and persists in print_queue mode."""
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "InjPrintQueue",
                "mode": "print_queue",
                "access_code": "12345678",
                "auto_dispatch": False,
                "gcode_injection": True,
            },
        )
        assert create_resp.status_code == 200, create_resp.text
        vp_id = create_resp.json()["id"]
        assert create_resp.json()["gcode_injection"] is True

        update_resp = await async_client.put(f"/api/v1/virtual-printers/{vp_id}", json={"gcode_injection": False})
        assert update_resp.status_code == 200
        assert update_resp.json()["gcode_injection"] is False


class TestVirtualPrinterAutoQueueModeAPI:
    """Integration tests for the new auto_queue mode + auto-dispatch validation."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_with_auto_queue_mode(self, async_client: AsyncClient):
        """auto_queue is a valid mode string (router-queue routing)."""
        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "AutoQueueVP",
                "mode": "auto_queue",
                "access_code": "12345678",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["mode"] == "auto_queue"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_print_queue_with_auto_dispatch_no_target_rejected(self, async_client: AsyncClient):
        """print_queue + auto_dispatch=true + no target_printer_id → 400.

        Without a target the upload has nowhere to land automatically, so the
        operator must either pick a target, switch to auto_queue, or disable
        auto_dispatch.
        """
        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "NoTargetAutoDispatch",
                "mode": "print_queue",
                "access_code": "12345678",
                "auto_dispatch": True,
            },
        )
        assert response.status_code == 400
        assert "Target Printer" in response.json()["detail"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_clear_target_with_auto_dispatch_rejected(self, async_client: AsyncClient, printer_factory):
        """PUT effective-state guard: clearing target while auto_dispatch=true → 400."""
        target = await printer_factory(name="TgtClearGuard")
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "ClearGuardVP",
                "mode": "print_queue",
                "access_code": "12345678",
                "target_printer_id": target.id,
                # auto_dispatch defaults to true
            },
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]

        # Try to clear target while auto_dispatch is still true → must fail
        bad = await async_client.put(
            f"/api/v1/virtual-printers/{vp_id}",
            json={"clear_target_printer": True},
        )
        assert bad.status_code == 400
        assert "Target Printer" in bad.json()["detail"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_clear_target_printer_works_when_safe(self, async_client: AsyncClient, printer_factory):
        """clear_target_printer sentinel actually clears target when paired
        with auto_dispatch=false (or a mode change to auto_queue/file_manager)."""
        target = await printer_factory(name="TgtSafeClear")
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "SafeClearVP",
                "mode": "print_queue",
                "access_code": "12345678",
                "target_printer_id": target.id,
                "auto_dispatch": False,
            },
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]
        assert create_resp.json()["target_printer_id"] == target.id

        # Clear while auto_dispatch=false (safe combo)
        cleared = await async_client.put(
            f"/api/v1/virtual-printers/{vp_id}",
            json={"clear_target_printer": True},
        )
        assert cleared.status_code == 200
        assert cleared.json()["target_printer_id"] is None

        # Verify persistence
        got = await async_client.get(f"/api/v1/virtual-printers/{vp_id}")
        assert got.json()["target_printer_id"] is None

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_switch_to_auto_queue_with_clear_target(self, async_client: AsyncClient, printer_factory):
        """Switching to auto_queue mode + clear_target_printer in one PUT
        should succeed even if auto_dispatch=true (auto_queue mode doesn't
        need a target — router picks one)."""
        target = await printer_factory(name="TgtAutoSwap")
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "AutoSwapVP",
                "mode": "print_queue",
                "access_code": "12345678",
                "target_printer_id": target.id,
            },
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]

        # Switch to auto_queue + clear target in one shot
        switched = await async_client.put(
            f"/api/v1/virtual-printers/{vp_id}",
            json={"mode": "auto_queue", "clear_target_printer": True},
        )
        assert switched.status_code == 200, switched.text
        body = switched.json()
        assert body["mode"] == "auto_queue"
        assert body["target_printer_id"] is None
        # auto_dispatch was true (default) — must remain true since auto_queue
        # is a valid combo with auto_dispatch=true.
        assert body["auto_dispatch"] is True


class TestVirtualPrinterProxySerial:
    """Proxy-mode VPs must surface the TARGET printer's serial in API responses.

    The bridge advertises the target's serial over SSDP and forwards the same
    serial, so the user should see one consistent identity per VP. Archive /
    queue / file-manager VPs keep the self-generated suffix-based serial since
    those modes never speak a target's identity (upstream #— / 7b4c5b3c)."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_proxy_vp_response_uses_target_printer_serial(self, async_client: AsyncClient, printer_factory):
        target = await printer_factory(name="Real X1C", access_code="REALCODE", serial_number="00M09A123456789")
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "ProxyVP",
                "mode": "proxy",
                "access_code": "12345678",
                "target_printer_id": target.id,
            },
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]
        assert create_resp.json()["serial"] == "00M09A123456789"

        get_resp = await async_client.get(f"/api/v1/virtual-printers/{vp_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["serial"] == "00M09A123456789"

        list_resp = await async_client.get("/api/v1/virtual-printers")
        assert list_resp.status_code == 200
        listed = next(p for p in list_resp.json()["printers"] if p["id"] == vp_id)
        assert listed["serial"] == "00M09A123456789"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_non_proxy_vp_keeps_self_generated_serial(self, async_client: AsyncClient, printer_factory):
        # print_queue / auto_queue / file_manager never advertise a target's
        # identity to the slicer — they synthesise their own serial.
        target = await printer_factory(name="Real X1C2", access_code="REALCODE", serial_number="00M09A987654321")
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "QueueVP",
                "mode": "print_queue",
                "access_code": "12345678",
                "target_printer_id": target.id,
            },
        )
        assert create_resp.status_code == 200
        assert create_resp.json()["serial"] != "00M09A987654321"
        # Synthesised serial follows _get_serial_for_model's <prefix><suffix> shape.
        assert len(create_resp.json()["serial"]) >= 8

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_proxy_vp_falls_back_to_self_generated_when_target_missing(
        self, async_client: AsyncClient, printer_factory, db_session
    ):
        # Defensive fallback: a proxy VP whose target_printer_id no longer
        # resolves must still render a card with the self-generated serial.
        from backend.app.models.virtual_printer import VirtualPrinter

        target = await printer_factory(name="Real X1C3", access_code="REALCODE", serial_number="00M09A555555555")
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "OrphanProxyVP",
                "mode": "proxy",
                "access_code": "12345678",
                "target_printer_id": target.id,
            },
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]

        # Orphan the target link directly (the create/update routes validate it).
        vp = await db_session.get(VirtualPrinter, vp_id)
        vp.target_printer_id = 999999
        await db_session.commit()

        get_resp = await async_client.get(f"/api/v1/virtual-printers/{vp_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["serial"] != "00M09A555555555"
        assert len(get_resp.json()["serial"]) >= 8


class TestVirtualPrinterAccessCodeInheritance:
    """Non-proxy VPs with a target printer must inherit the target's access
    code at write time (upstream #— / 19073f5c).

    The live-mirror bridge forwards the slicer's MQTT/RTSPS auth bytes to the
    real printer — if the codes diverge the slicer binds the VP but the bridge
    fails at the second hop. The route layer force-derives the code on every
    create / update so a non-UI client can't introduce a divergence either.
    (Mode strings are BamDude's — 'print_queue'/'file_manager' — not upstream's
    'queue'/'archive' aliases.)"""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_with_target_ignores_submitted_access_code(
        self, async_client: AsyncClient, printer_factory, db_session
    ):
        from sqlalchemy import select

        from backend.app.models.virtual_printer import VirtualPrinter

        target = await printer_factory(name="Real X1C", access_code="REALCODE")

        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "QueueVP",
                "mode": "print_queue",
                "access_code": "WRONGAAA",
                "target_printer_id": target.id,
            },
        )
        assert response.status_code == 200
        vp_id = response.json()["id"]
        assert response.json()["access_code_set"] is True

        vp = (await db_session.execute(select(VirtualPrinter).where(VirtualPrinter.id == vp_id))).scalar_one()
        assert vp.access_code == "REALCODE"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_with_target_and_no_access_code_still_enables(
        self, async_client: AsyncClient, printer_factory
    ):
        """A non-proxy VP with a target set can be enabled without supplying
        access_code separately — the inheritance makes the explicit field
        redundant, and the validator now knows this."""
        target = await printer_factory(name="Real X1C", access_code="REALCODE")

        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "QueueVP",
                "mode": "print_queue",
                "target_printer_id": target.id,
                "bind_ip": "192.168.1.50",
                "enabled": True,
            },
        )
        assert response.status_code == 200
        assert response.json()["access_code_set"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_create_without_target_still_requires_access_code_on_enable(self, async_client: AsyncClient):
        """The relaxation only kicks in when a target is set. A standalone
        non-proxy VP still needs its own access code."""
        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "StandaloneVP",
                "mode": "file_manager",
                "bind_ip": "192.168.1.51",
                "enabled": True,
            },
        )
        assert response.status_code == 400
        assert "access code" in response.json()["detail"].lower()

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_target_resyncs_access_code(self, async_client: AsyncClient, printer_factory, db_session):
        from sqlalchemy import select

        from backend.app.models.virtual_printer import VirtualPrinter

        first = await printer_factory(name="Printer A", access_code="AAAAAAAA")
        second = await printer_factory(name="Printer B", access_code="BBBBBBBB")

        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "MovingTarget",
                "mode": "print_queue",
                "target_printer_id": first.id,
            },
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]

        vp = (await db_session.execute(select(VirtualPrinter).where(VirtualPrinter.id == vp_id))).scalar_one()
        assert vp.access_code == "AAAAAAAA"

        update_resp = await async_client.put(
            f"/api/v1/virtual-printers/{vp_id}",
            json={"target_printer_id": second.id},
        )
        assert update_resp.status_code == 200

        await db_session.refresh(vp)
        assert vp.access_code == "BBBBBBBB"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_update_explicit_access_code_with_target_is_overridden(
        self, async_client: AsyncClient, printer_factory, db_session
    ):
        """An update that submits both an explicit access_code AND keeps a
        target_printer_id silently uses the target's code — belt-and-braces
        for non-UI clients that might try to set a divergent value."""
        from sqlalchemy import select

        from backend.app.models.virtual_printer import VirtualPrinter

        target = await printer_factory(name="Real X1C", access_code="REALCODE")

        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={
                "name": "BeltBraces",
                "mode": "print_queue",
                "target_printer_id": target.id,
            },
        )
        assert create_resp.status_code == 200
        vp_id = create_resp.json()["id"]

        update_resp = await async_client.put(
            f"/api/v1/virtual-printers/{vp_id}",
            json={"access_code": "FORGEDCD"},
        )
        assert update_resp.status_code == 200

        vp = (await db_session.execute(select(VirtualPrinter).where(VirtualPrinter.id == vp_id))).scalar_one()
        assert vp.access_code == "REALCODE"


class TestH2cCodeBySerialApi:
    """An H2C is an O1C or an O1C2; the slicer only syncs when the VP reports the right one."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize(("serial", "code"), [("31B8BP610600650", "O1C2"), ("0948BB540200427", "O1C")])
    async def test_a_proxy_for_an_h2c_reports_its_code_by_serial(
        self, async_client: AsyncClient, printer_factory, serial, code
    ):
        target = await printer_factory(name="Real H2C", model="H2C", serial_number=serial)

        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={"name": "ProxyH2C", "mode": "proxy", "target_printer_id": target.id},
        )

        assert create_resp.status_code == 200
        assert create_resp.json()["model"] == code

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_proxy_moved_to_an_h2c_follows_its_serial(self, async_client: AsyncClient, printer_factory):
        """A queue VP's model is the card's pick (by the same serial rule); a proxy inherits it."""
        first = await printer_factory(name="Newer H2C", model="H2C", serial_number="31B8BP610600650")
        second = await printer_factory(name="Older H2C", model="H2C", serial_number="0948BB540200427")
        create_resp = await async_client.post(
            "/api/v1/virtual-printers",
            json={"name": "MovedH2C", "mode": "proxy", "target_printer_id": first.id},
        )
        assert create_resp.json()["model"] == "O1C2"

        update_resp = await async_client.put(
            f"/api/v1/virtual-printers/{create_resp.json()['id']}",
            json={"target_printer_id": second.id},
        )

        assert update_resp.status_code == 200
        assert update_resp.json()["model"] == "O1C"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_list_names_each_models_serial_family(self, async_client: AsyncClient):
        families = (await async_client.get("/api/v1/virtual-printers")).json()["model_serial_prefixes"]

        assert families["O1C2"] == "31B"
        assert families["O1C"] == "094"


class TestSlicerCertInstallerApi:
    """The script that adds this installation's CA to the slicers (upstream Bambuddy)."""

    @pytest.fixture(autouse=True)
    def _certs_in_tmp(self, tmp_path, monkeypatch):
        from backend.app.services.virtual_printer import virtual_printer_manager

        monkeypatch.setattr(virtual_printer_manager, "_base_dir", tmp_path)

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("platform", "filename"), [("windows", "bamdude-slicer-cert.cmd"), ("unix", "bamdude-slicer-cert.sh")]
    )
    async def test_the_script_carries_this_installations_ca(self, async_client: AsyncClient, platform, filename):
        ca = (await async_client.get("/api/v1/virtual-printers/ca-certificate")).json()

        response = await async_client.get(f"/api/v1/virtual-printers/ca-certificate/installer/{platform}")

        assert response.status_code == 200
        body = response.json()
        assert body["filename"] == filename
        assert ca["fingerprint_sha256"] in body["content"]
        pem_line = ca["pem"].strip().splitlines()[1]
        assert pem_line in body["content"]
        assert ("\r\n" in body["content"]) is (platform == "windows")

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_an_unknown_platform_is_refused(self, async_client: AsyncClient):
        response = await async_client.get("/api/v1/virtual-printers/ca-certificate/installer/amiga")

        assert response.status_code == 422


class TestVirtualPrinterSendToLibraryAPI:
    """«Send» goes to the library (#153): on for a VP made now, a round trip through PUT and GET."""

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_a_new_virtual_printer_takes_it_on(self, async_client: AsyncClient):
        response = await async_client.post(
            "/api/v1/virtual-printers",
            json={"name": "SendDefault", "mode": "auto_queue", "access_code": "12345678"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["send_to_library"] is True

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_put_switches_it_and_get_reads_it(self, async_client: AsyncClient):
        vp_id = (
            await async_client.post(
                "/api/v1/virtual-printers",
                json={"name": "SendRoundTrip", "mode": "auto_queue", "access_code": "12345678"},
            )
        ).json()["id"]

        update = await async_client.put(f"/api/v1/virtual-printers/{vp_id}", json={"send_to_library": False})
        assert update.status_code == 200, update.text
        assert update.json()["send_to_library"] is False
        # null is "not sent": the setting stays as it is.
        update = await async_client.put(f"/api/v1/virtual-printers/{vp_id}", json={"send_to_library": None})
        assert update.json()["send_to_library"] is False
        assert (await async_client.get(f"/api/v1/virtual-printers/{vp_id}")).json()["send_to_library"] is False
