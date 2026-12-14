"""A label printer on the farm's network (upstream #3612, spec G04 N29 F1, F3–F7).

A person adds it, the bridge doors refuse it, a label is drawn for its medium, and the
server delivers its queue itself (``services/label_sender``) against a fake printer.
"""

from __future__ import annotations

import asyncio
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.label_device import LabelDevice, LabelJob
from backend.app.models.label_template import LabelTemplate
from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.services.label_printers import brother_ql
from backend.app.services.label_reclaim import reclaim_stale_jobs
from backend.app.services.label_sender import LabelSender
from backend.tests.fake_brother_ql import FakePrinter, status_block

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

BRIDGE_REPORT = {
    "installation_id": "11111111-2222-3333-4444-555555555555",
    "driver": "niimbot",
    "model": "B1",
    "transport": "serial",
    "printer_reachable": True,
}


@pytest.fixture
async def labels_enabled(db_session: AsyncSession) -> None:
    db_session.add(Settings(key="device_labels_enabled", value="true"))
    await db_session.commit()


def _elements() -> list[dict]:
    return [
        {
            "type": "text",
            "x_mm": 1.5,
            "y_mm": 1.5,
            "w_mm": 25.0,
            "h_mm": 4.0,
            "content": "{display_name}",
            "size_mm": 4.0,
            "bold": True,
        }
    ]


async def _template(db_session: AsyncSession, name: str, width: float, height: float) -> LabelTemplate:
    row = LabelTemplate(name=name, width_mm=width, height_mm=height, shape="rect", elements=_elements())
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)
    return row


async def _network(db_session: AsyncSession, **overrides) -> LabelDevice:
    fields = {
        "installation_id": f"net:{uuid.uuid4()}",
        "driver": "brother_ql",
        "transport": "network",
        "address": "127.0.0.1:9100",
        "model": "QL-820NWB",
        "media": "62",
        "enabled": True,
        "density": 3,
        "dots_per_mm": 300 / 25.4,
        "printer_reachable": False,
    }
    fields.update(overrides)
    device = LabelDevice(**fields)
    db_session.add(device)
    await db_session.commit()
    await db_session.refresh(device)
    return device


async def _bridge(db_session: AsyncSession) -> LabelDevice:
    device = LabelDevice(
        installation_id=BRIDGE_REPORT["installation_id"],
        driver="niimbot",
        model="B1",
        transport="serial",
        address="COM3",
        enabled=True,
        density=3,
        cassette_width_mm=40.0,
        cassette_height_mm=20.0,
        printer_reachable=True,
    )
    db_session.add(device)
    await db_session.commit()
    await db_session.refresh(device)
    return device


async def _spools(db_session: AsyncSession, count: int = 1) -> list[Spool]:
    rows = [Spool(material="PLA", brand="Polymaker", color_name=f"Ivory {i}", label_weight=1000) for i in range(count)]
    db_session.add_all(rows)
    await db_session.commit()
    for row in rows:
        await db_session.refresh(row)
    return rows


async def _job(db_session: AsyncSession, device: LabelDevice, *, status: str = "queued", **overrides) -> LabelJob:
    image = Image.new("1", (696, 260), 1)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    fields = {
        "device_id": device.id,
        "width_mm": 58.0,
        "height_mm": 22.0,
        "copies": 1,
        "image_png": buffer.getvalue(),
        "status": status,
    }
    fields.update(overrides)
    job = LabelJob(**fields)
    db_session.add(job)
    await db_session.commit()
    await db_session.refresh(job)
    return job


def _png_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as image:
        return image.size


async def _fresh(db_session: AsyncSession, model, row_id: int):
    """The row as the database has it now (another session may have written it)."""
    query = select(model).where(model.id == row_id).execution_options(populate_existing=True)
    return (await db_session.execute(query)).scalar_one()


# ── Adding and editing ───────────────────────────────────────────────────────


class TestAdding:
    async def test_a_person_adds_a_network_printer_adopted_at_once(self, async_client: AsyncClient, db_session):
        response = await async_client.post(
            "/api/v1/label-devices/network",
            json={"name": " Shelf ", "address": "192.168.1.40", "model": "QL-820NWB", "media": "62"},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["installation_id"].startswith("net:")
        assert body["enabled"] is True and body["network"] is True
        assert body["address"] == "192.168.1.40:9100"
        assert body["name"] == "Shelf" and body["media"] == "62"
        assert body["dots_per_mm"] == pytest.approx(300 / 25.4)
        row = (await db_session.execute(select(LabelDevice))).scalars().one()
        assert (row.transport, row.driver) == ("network", "brother_ql")

    @pytest.mark.parametrize(
        "body",
        [
            {"address": "169.254.169.254", "model": "QL-820NWB", "media": "62"},
            {"address": "http://192.168.1.40", "model": "QL-820NWB", "media": "62"},
            {"address": "192.168.1.40", "model": "QL-1100", "media": "62"},
            {"address": "192.168.1.40", "model": "QL-820NWB", "media": "103"},
        ],
    )
    async def test_a_bad_address_model_or_media_is_refused(self, async_client: AsyncClient, db_session, body):
        response = await async_client.post("/api/v1/label-devices/network", json=body)
        assert response.status_code == 422
        assert (await db_session.execute(select(LabelDevice))).scalars().all() == []

    async def test_the_form_offers_the_catalogue(self, async_client: AsyncClient):
        body = (await async_client.get("/api/v1/label-devices/network-options")).json()
        assert {"QL-600", "QL-800", "QL-810W", "QL-820NWB"} == set(body["models"])
        die_cut = next(row for row in body["media"] if row["id"] == "62x29")
        assert die_cut["die_cut"] is True and die_cut["printable_length_mm"] == pytest.approx(22.9, abs=0.05)
        assert body["default_port"] == 9100

    async def test_a_network_printer_is_edited_and_a_bridge_one_is_not(self, async_client: AsyncClient, db_session):
        network = await _network(db_session)
        bridge = await _bridge(db_session)
        response = await async_client.patch(
            f"/api/v1/label-devices/{network.id}", json={"address": "printer.local:9200", "media": "62x29"}
        )
        assert response.status_code == 200, response.text
        assert (response.json()["address"], response.json()["media"]) == ("printer.local:9200", "62x29")

        assert (
            await async_client.patch(f"/api/v1/label-devices/{bridge.id}", json={"address": "10.0.0.5"})
        ).status_code == 422
        assert (
            await async_client.patch(f"/api/v1/label-devices/{network.id}", json={"media": "bogus"})
        ).status_code == 422
        assert (await _fresh(db_session, LabelDevice, network.id)).media == "62x29"

    async def test_null_in_a_network_field_changes_nothing(self, async_client: AsyncClient, db_session):
        network = await _network(db_session)
        response = await async_client.patch(
            f"/api/v1/label-devices/{network.id}", json={"address": None, "model": None, "media": None}
        )
        assert response.status_code == 200
        row = await _fresh(db_session, LabelDevice, network.id)
        assert (row.address, row.model, row.media) == ("127.0.0.1:9100", "QL-820NWB", "62")

    async def test_the_address_is_shown_only_to_who_manages_devices(self, db_session):
        from backend.app.api.routes.label_devices import list_devices

        network = await _network(db_session)
        await _bridge(db_session)

        class Reader:
            def has_permission(self, permission: str) -> bool:
                return permission == "label_devices:read"

        rows = {row.id: row for row in await list_devices(db=db_session, user=Reader())}
        assert rows[network.id].address is None
        assert rows[network.id].media == "62" and rows[network.id].model == "QL-820NWB"
        assert [row.address for row in rows.values() if not row.network] == ["COM3"]
        assert {row.address for row in await list_devices(db=db_session, user=None)} == {None, "COM3"}


# ── The bridge doors ─────────────────────────────────────────────────────────


class TestTheBridgeIsKeptOut:
    async def test_a_poll_with_a_network_id_is_refused(self, async_client: AsyncClient, labels_enabled, db_session):
        response = await async_client.post(
            "/api/v1/label-devices/poll", json={**BRIDGE_REPORT, "installation_id": "net:abc"}
        )
        assert response.status_code == 403
        assert (await db_session.execute(select(LabelDevice))).scalars().all() == []

    async def test_a_poll_with_the_network_transport_is_refused(
        self, async_client: AsyncClient, labels_enabled, db_session
    ):
        response = await async_client.post("/api/v1/label-devices/poll", json={**BRIDGE_REPORT, "transport": "network"})
        assert response.status_code == 403
        assert (await db_session.execute(select(LabelDevice))).scalars().all() == []

    async def test_a_poll_naming_a_stored_network_row_writes_nothing(
        self, async_client: AsyncClient, labels_enabled, db_session
    ):
        network = await _network(db_session, installation_id="hand-made")
        response = await async_client.post(
            "/api/v1/label-devices/poll", json={**BRIDGE_REPORT, "installation_id": "hand-made"}
        )
        assert response.status_code == 403
        row = await _fresh(db_session, LabelDevice, network.id)
        assert (row.model, row.transport, row.address) == ("QL-820NWB", "network", "127.0.0.1:9100")

    @pytest.mark.parametrize("installation_id", ["net:x", "hand-made"])
    async def test_a_result_for_a_network_printer_is_refused(
        self, async_client: AsyncClient, labels_enabled, db_session, installation_id
    ):
        network = await _network(db_session, installation_id=installation_id)
        job = await _job(db_session, network, status="claimed")
        response = await async_client.post(
            f"/api/v1/label-devices/jobs/{job.id}/result",
            params={"installation_id": installation_id},
            json={"ok": True},
        )
        assert response.status_code == 403
        assert (await _fresh(db_session, LabelJob, job.id)).status == "claimed"


# ── Printing ─────────────────────────────────────────────────────────────────


class TestPrinting:
    async def test_a_label_is_drawn_for_the_medium(self, async_client: AsyncClient, labels_enabled, db_session):
        device = await _network(db_session)
        template = await _template(db_session, "Spool 58 x 22", 58.0, 22.0)
        (spool,) = await _spools(db_session)
        response = await async_client.post(
            "/api/v1/label-jobs",
            json={"device_id": device.id, "spools": [{"id": spool.id}], "template_id": template.id},
        )
        assert response.status_code == 201, response.text
        job = await _fresh(db_session, LabelJob, response.json()[0]["id"])
        assert _png_size(job.image_png) == (696, round(22.0 * 300 / 25.4))

    async def test_a_design_that_does_not_fit_is_refused_with_both_sizes(
        self, async_client: AsyncClient, labels_enabled, db_session
    ):
        device = await _network(db_session, media="62x29")
        template = await _template(db_session, "Box 62 x 29", 62.0, 29.0)
        (spool,) = await _spools(db_session)
        response = await async_client.post(
            "/api/v1/label-jobs",
            json={"device_id": device.id, "spools": [{"id": spool.id}], "template_id": template.id},
        )
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail["error"] == "design_does_not_fit"
        assert "62 x 29" in detail["message"] and "62x29" in detail["message"]

    async def test_a_request_takes_at_most_a_hundred_labels(
        self, async_client: AsyncClient, labels_enabled, db_session
    ):
        device = await _network(db_session)
        template = await _template(db_session, "Spool 58 x 22", 58.0, 22.0)
        spools = await _spools(db_session, 51)
        response = await async_client.post(
            "/api/v1/label-jobs",
            json={
                "device_id": device.id,
                "spools": [{"id": spool.id} for spool in spools],
                "template_id": template.id,
                "copies": 2,
            },
        )
        assert response.status_code == 422
        assert "100" in response.json()["detail"]
        assert (await db_session.execute(select(LabelJob))).scalars().all() == []

    async def test_a_request_takes_at_most_four_metres(self, async_client: AsyncClient, labels_enabled, db_session):
        device = await _network(db_session)
        template = await _template(db_session, "Holder 74 x 33", 74.0, 33.0)
        spools = await _spools(db_session, 30)
        response = await async_client.post(
            "/api/v1/label-jobs",
            json={
                "device_id": device.id,
                "spools": [{"id": spool.id} for spool in spools],
                "template_id": template.id,
                "copies": 2,
            },
        )
        assert response.status_code == 422
        assert "4 m" in response.json()["detail"]

    async def test_no_design_named_takes_the_largest_that_fits(
        self, async_client: AsyncClient, labels_enabled, db_session
    ):
        device = await _network(db_session, media="62x29")
        await _template(db_session, "Small 40 x 20", 40.0, 20.0)
        await _template(db_session, "Spool 58 x 22", 58.0, 22.0)
        await _template(db_session, "Box 62 x 29", 62.0, 29.0)
        (spool,) = await _spools(db_session)
        response = await async_client.post(
            "/api/v1/label-jobs", json={"device_id": device.id, "spools": [{"id": spool.id}]}
        )
        assert response.status_code == 201, response.text
        assert (response.json()[0]["width_mm"], response.json()[0]["height_mm"]) == (58.0, 22.0)

    async def test_a_printer_with_no_media_is_refused(self, async_client: AsyncClient, labels_enabled, db_session):
        device = await _network(db_session, media=None)
        template = await _template(db_session, "Spool 58 x 22", 58.0, 22.0)
        (spool,) = await _spools(db_session)
        response = await async_client.post(
            "/api/v1/label-jobs",
            json={"device_id": device.id, "spools": [{"id": spool.id}], "template_id": template.id},
        )
        assert response.status_code == 409

    async def test_the_preview_is_the_picture_the_printer_gets(
        self, async_client: AsyncClient, labels_enabled, db_session
    ):
        device = await _network(db_session, media="62x29")
        template = await _template(db_session, "Small 40 x 20", 40.0, 20.0)
        (spool,) = await _spools(db_session)
        response = await async_client.post(
            "/api/v1/label-jobs/preview",
            json={"device_id": device.id, "spool": {"id": spool.id}, "template_id": template.id},
        )
        assert response.status_code == 200
        assert _png_size(response.content) == (696, 271)

    async def test_the_list_says_which_designs_fit_the_medium(
        self, async_client: AsyncClient, labels_enabled, db_session
    ):
        device = await _network(db_session, media="62x29")
        fits = await _template(db_session, "Spool 58 x 22", 58.0, 22.0)
        too_big = await _template(db_session, "Box 62 x 29", 62.0, 29.0)
        rows = (await async_client.get("/api/v1/label-devices")).json()
        ids = next(row for row in rows if row["id"] == device.id)["fitting_design_ids"]
        assert fits.id in ids and too_big.id not in ids

    async def test_the_test_label_goes_through_the_queue(self, async_client: AsyncClient, labels_enabled, db_session):
        device = await _network(db_session, media="62x29")
        bridge = await _bridge(db_session)
        response = await async_client.post(f"/api/v1/label-devices/{device.id}/test")
        assert response.status_code == 201, response.text
        job = await _fresh(db_session, LabelJob, response.json()["id"])
        assert job.status == "queued" and job.spool_id is None
        assert _png_size(job.image_png) == (696, 271)
        assert (await async_client.post(f"/api/v1/label-devices/{bridge.id}/test")).status_code == 409


# ── Restart, reclaim and the sender ──────────────────────────────────────────


def _long_ago() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)


class TestRestartAndReclaim:
    async def test_the_reclaim_sweep_leaves_network_jobs_alone(self, db_session):
        network = await _network(db_session)
        bridge = await _bridge(db_session)
        network_job = await _job(db_session, network, status="claimed", claimed_at=_long_ago())
        bridge_job = await _job(db_session, bridge, status="claimed", claimed_at=_long_ago())
        await reclaim_stale_jobs(db_session, older_than_seconds=300, max_attempts=3)
        assert (await _fresh(db_session, LabelJob, network_job.id)).status == "claimed"
        assert (await _fresh(db_session, LabelJob, bridge_job.id)).status == "queued"

    async def test_a_network_job_cut_off_by_a_restart_fails_and_is_not_queued_again(self, db_session):
        network = await _network(db_session)
        bridge = await _bridge(db_session)
        network_job = await _job(db_session, network, status="claimed", claimed_at=_long_ago())
        bridge_job = await _job(db_session, bridge, status="claimed", claimed_at=_long_ago())
        await LabelSender()._fail_interrupted()
        settled = await _fresh(db_session, LabelJob, network_job.id)
        assert settled.status == "failed" and "check whether it printed" in settled.error
        assert (await _fresh(db_session, LabelJob, bridge_job.id)).status == "claimed"


async def _wait_for(db_session: AsyncSession, job_id: int, statuses: set[str], timeout: float = 15.0) -> LabelJob:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        job = await _fresh(db_session, LabelJob, job_id)
        if job.status in statuses or asyncio.get_running_loop().time() > deadline:
            return job
        await asyncio.sleep(0.05)


def _job_size(job: LabelJob, device: LabelDevice) -> int:
    return len(brother_ql.prepare_png(job.image_png, job.copies, tape=device.media, model=device.model).data)


class TestTheSender:
    async def test_a_queued_label_is_printed(self, labels_enabled, db_session):
        device = await _network(db_session)
        job = await _job(db_session, device, copies=2)
        async with FakePrinter(reply=status_block(), confirm=2, job_size=_job_size(job, device)) as printer:
            device.address = f"127.0.0.1:{printer.port}"
            await db_session.commit()
            sender = LabelSender()
            sender.start()
            try:
                settled = await _wait_for(db_session, job.id, {"printed", "failed"})
            finally:
                await sender.stop()
        assert (settled.status, settled.error) == ("printed", None)
        row = await _fresh(db_session, LabelDevice, device.id)
        assert row.printer_reachable is True and row.last_seen_at is not None

    async def test_a_printer_with_its_cover_open_fails_the_job_and_gets_nothing(self, labels_enabled, db_session):
        device = await _network(db_session)
        job = await _job(db_session, device)
        async with FakePrinter(reply=status_block(err2=0x10), confirm=0, job_size=_job_size(job, device)) as printer:
            device.address = f"127.0.0.1:{printer.port}"
            await db_session.commit()
            sender = LabelSender()
            sender.start()
            try:
                settled = await _wait_for(db_session, job.id, {"printed", "failed"})
            finally:
                await sender.stop()
        assert settled.status == "failed" and "cover open" in settled.error
        assert printer.job_bytes == 0

    async def test_a_stored_unsafe_address_fails_without_a_connection(self, labels_enabled, db_session, monkeypatch):
        device = await _network(db_session, address="169.254.169.254:9100")
        job = await _job(db_session, device)

        async def never(*args, **kwargs):
            raise AssertionError("connected to an unsafe address")

        monkeypatch.setattr(brother_ql, "deliver", never)
        sender = LabelSender()
        sender.start()
        try:
            settled = await _wait_for(db_session, job.id, {"printed", "failed"})
        finally:
            await sender.stop()
        assert settled.status == "failed" and "not valid" in settled.error
        assert "169.254" not in settled.error

    async def test_nothing_is_taken_while_the_subsystem_is_off(self, db_session):
        device = await _network(db_session)
        job = await _job(db_session, device)
        sender = LabelSender()
        sender.start()
        try:
            await asyncio.sleep(0.3)
        finally:
            await sender.stop()
        assert (await _fresh(db_session, LabelJob, job.id)).status == "queued"

    async def test_an_outcome_never_overwrites_a_job_settled_elsewhere(self, db_session):
        from backend.app.services.label_sender import _Claim

        device = await _network(db_session)
        job = await _job(db_session, device, status="failed", error="cancelled by hand")
        claim = _Claim(job.id, device.id, job.image_png, 1, device.address, device.model, device.media)
        await LabelSender()._finish(claim, ok=True, error=None, started=0.0, summary="test", reachable=True)
        assert (await _fresh(db_session, LabelJob, job.id)).status == "failed"

    async def test_restore_waits_for_a_send_and_refuses_while_it_lasts(self, labels_enabled, db_session, monkeypatch):
        device = await _network(db_session)
        job = await _job(db_session, device)
        sending, release = asyncio.Event(), asyncio.Event()

        async def slow(*args, **kwargs):
            sending.set()
            await release.wait()

        monkeypatch.setattr(brother_ql, "deliver", slow)
        sender = LabelSender()
        sender.start()
        try:
            await asyncio.wait_for(sending.wait(), 10)
            assert await sender.quiesce_for_restore(timeout=0.2) is False
            assert sender.admitting is False
            later = await _job(db_session, device)
            release.set()
            assert await sender.quiesce_for_restore(timeout=5) is True
            assert (await _fresh(db_session, LabelJob, job.id)).status == "printed"
            # Admission stays closed until the process restarts.
            sender.wake()
            await asyncio.sleep(0.2)
            assert (await _fresh(db_session, LabelJob, later.id)).status == "queued"
        finally:
            await sender.stop()


# ── m305 ─────────────────────────────────────────────────────────────────────


class TestMigration:
    async def test_the_columns_are_added_once_and_a_bridge_row_keeps_eight_dots(self):
        from sqlalchemy.ext.asyncio import create_async_engine

        from backend.app.migrations import m305_network_label_printers as m305

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(
                    "CREATE TABLE label_devices (id INTEGER PRIMARY KEY, installation_id VARCHAR(64))"
                )
                await conn.exec_driver_sql("INSERT INTO label_devices (installation_id) VALUES ('bridge')")
                await m305.upgrade(conn)
                await m305.upgrade(conn)
                row = (await conn.exec_driver_sql("SELECT dots_per_mm, media FROM label_devices")).one()
                assert (row[0], row[1]) == (8, None)
        finally:
            await engine.dispose()

    async def test_the_spool_design_for_62_mm_tape_is_seeded_once(self, test_engine):
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from backend.app.migrations import m305_network_label_printers as m305
        from backend.app.services.label_seed import NETWORK_STARTER_TEMPLATE

        sessions = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
        await m305.seed(sessions)
        await m305.seed(sessions)
        async with sessions() as db:
            rows = (
                (await db.execute(select(LabelTemplate).where(LabelTemplate.name == NETWORK_STARTER_TEMPLATE["name"])))
                .scalars()
                .all()
            )
        assert len(rows) == 1
        design = rows[0]
        assert (design.width_mm, design.height_mm, design.target, design.builtin_key) == (58.0, 22.0, "thermal", None)
        from backend.app.services import label_network

        assert label_network.placement(58.0, 22.0, label_network.medium("62x29")) == "as_drawn"
        assert label_network.placement(58.0, 22.0, label_network.medium("62")) == "as_drawn"
