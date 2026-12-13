"""Every camera route has the printer camera's two doors (upstream #3707).

A server-side integration had to mint a stream token and send it as ``?token=`` in the URL, where
a reverse proxy's access log keeps it. The printer stream and snapshot already took the ordinary
headers (OrcaBamDude spec r2 §11); the plate-detection reference picture and a standalone camera's
stream and snapshot took only the token. Now they take both, and neither door falls back on the
other: an invalid header is refused even beside a valid token.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from backend.app.core.auth import create_camera_stream_token
from backend.app.services.camera_metrics import CameraCaptureResult
from backend.tests.auth_helpers import mint_test_authority
from backend.tests.integration.test_connector_camera import JPEG, _headerless, _key

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

THUMB = b"\xff\xd8\xff\xe0reference"


@pytest.fixture(autouse=True)
def _clean():
    from backend.app.api.routes import cameras

    registries = (
        cameras._last_frames,
        cameras._last_frame_times,
        cameras._snapshot_frames,
        cameras._snapshot_frame_times,
    )
    for registry in registries:
        registry.clear()
    yield
    for registry in registries:
        registry.clear()


@pytest.fixture
def capture():
    with patch("backend.app.services.camera_runtime.capture", new_callable=AsyncMock) as mocked:
        mocked.return_value = CameraCaptureResult(JPEG, "fresh")
        yield mocked


@pytest.fixture
def references():
    with (
        patch("backend.app.services.plate_detection.is_plate_detection_available", return_value=True),
        patch("backend.app.services.plate_detection.PlateDetector.get_reference_thumbnail", return_value=THUMB),
    ):
        yield


async def _camera(async_client) -> int:
    created = await async_client.post(
        "/api/v1/cameras/", json={"name": "Shelf", "camera_type": "mjpeg", "url": "http://192.0.2.50/stream"}
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


@pytest.mark.parametrize("header", ["key", "bearer"])
async def test_a_key_reads_a_standalone_snapshot_without_a_token(async_client, db_session, capture, header):
    camera_id = await _camera(async_client)
    raw = await _key(db_session)
    headers = {"X-API-Key": raw} if header == "key" else {"Authorization": f"Bearer {raw}"}

    async with _headerless(async_client) as client:
        response = await client.get(f"/api/v1/cameras/{camera_id}/snapshot", headers=headers)

    assert response.status_code == 200 and response.content == JPEG


async def test_an_invalid_header_beside_a_valid_token_is_refused(async_client, capture):
    camera_id = await _camera(async_client)
    token = await create_camera_stream_token(authority=await mint_test_authority())

    async with _headerless(async_client) as client:
        response = await client.get(
            f"/api/v1/cameras/{camera_id}/snapshot", params={"token": token}, headers={"X-API-Key": "bd_not-a-key"}
        )

    assert response.status_code == 401
    capture.assert_not_awaited()


async def test_a_key_without_status_scope_sees_no_standalone_camera(async_client, db_session, capture):
    camera_id = await _camera(async_client)
    raw = await _key(db_session, can_read_status=False)

    async with _headerless(async_client) as client:
        snapshot = await client.get(f"/api/v1/cameras/{camera_id}/snapshot", headers={"X-API-Key": raw})
        stream = await client.get(f"/api/v1/cameras/{camera_id}/stream", headers={"X-API-Key": raw})

    assert snapshot.status_code == 403 and stream.status_code == 403
    capture.assert_not_awaited()


async def test_the_standalone_token_door_is_unchanged(async_client, capture):
    camera_id = await _camera(async_client)
    token = await create_camera_stream_token(authority=await mint_test_authority())

    async with _headerless(async_client) as client:
        with_token = await client.get(f"/api/v1/cameras/{camera_id}/snapshot", params={"token": token})
        without = await client.get(f"/api/v1/cameras/{camera_id}/snapshot")

    assert with_token.status_code == 200 and with_token.content == JPEG
    assert without.status_code == 401


async def test_a_key_reads_a_plate_reference_picture(async_client, db_session, printer_factory, references):
    printer = await printer_factory()
    raw = await _key(db_session)

    async with _headerless(async_client) as client:
        response = await client.get(
            f"/api/v1/printers/{printer.id}/camera/plate-detection/references/0/thumbnail", headers={"X-API-Key": raw}
        )

    assert response.status_code == 200 and response.content == THUMB


async def test_a_key_limited_to_another_printer_reads_no_reference(
    async_client, db_session, printer_factory, references
):
    allowed, other = await printer_factory(), await printer_factory()
    raw = await _key(db_session, printer_ids=[allowed.id])

    async with _headerless(async_client) as client:
        response = await client.get(
            f"/api/v1/printers/{other.id}/camera/plate-detection/references/0/thumbnail", headers={"X-API-Key": raw}
        )

    assert response.status_code == 403


async def test_the_reference_token_door_is_unchanged(async_client, printer_factory, references):
    printer = await printer_factory()
    token = await create_camera_stream_token(authority=await mint_test_authority())
    path = f"/api/v1/printers/{printer.id}/camera/plate-detection/references/0/thumbnail"

    async with _headerless(async_client) as client:
        with_token = await client.get(path, params={"token": token})
        without = await client.get(path)

    assert with_token.status_code == 200 and with_token.content == THUMB
    assert without.status_code == 401
