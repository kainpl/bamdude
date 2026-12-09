"""Photos of a downtime record, in their own store (``services/downtime_photos``).

The library's rule, in its own code: a picture is decoded, saved again without its metadata and
a small copy made; at most 30 per record; the files leave the disk only after the commit that
removed their rows (a rollback keeps them); a full restore closes the store first (503). The two
pictures take a media token and the record's printer scope. A frame an HMS error or an AI pause
already took becomes a photo of the record, captioned with the event.
"""

from __future__ import annotations

import io
from datetime import datetime

import pytest
from PIL import Image
from sqlalchemy import select

from backend.app.models.downtime import DowntimeEvent, DowntimePhoto
from backend.app.models.settings import Settings
from backend.app.services import downtime_photos, downtime_records, downtime_triggers
from backend.app.services.downtime_records import Trigger
from backend.app.services.maintenance_reset import NOBODY
from backend.tests.integration.test_media_token import _mint, _raw_get
from backend.tests.integration.test_printer_scope_n62 import farm  # noqa: F401 -- N62's person fixture

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/downtime/records"


@pytest.fixture(autouse=True)
def _open_store():
    downtime_photos.photo_writes.closed = False
    yield
    downtime_photos.photo_writes.closed = False


@pytest.fixture
async def on(db_session):
    row = await db_session.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    if row is None:
        db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    else:
        row.value = "true"
    await db_session.commit()
    return db_session


def _png(size=(40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 10, 10)).save(buffer, "PNG")
    return buffer.getvalue()


async def _record(db, printer_id: int) -> int:
    record = await downtime_records.open_manual(
        db,
        printer_id,
        started_at=datetime(2026, 12, 1, 8, 0),
        ended_at=datetime(2026, 12, 1, 9, 0),
        cause_id=None,
        description=None,
        performer=NOBODY,
    )
    await db.commit()
    return record.id


async def _upload(client, record_id: int, content: bytes, caption: str | None = None, headers=None):
    return await client.post(
        f"{API}/{record_id}/photos",
        files={"file": ("nozzle.png", content, "image/png")},
        data={"caption": caption} if caption is not None else {},
        headers=headers or {},
    )


async def _photo(db, photo_id: int) -> DowntimePhoto | None:
    return await db.scalar(
        select(DowntimePhoto).where(DowntimePhoto.id == photo_id).execution_options(populate_existing=True)
    )


class TestPhotos:
    async def test_add_list_caption_and_delete(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        record_id = await _record(on, printer.id)

        added = await _upload(async_client, record_id, _png(), caption="  Burnt  heater ")
        assert added.status_code == 201, added.text
        photo_id = added.json()["id"]
        row = await _photo(on, photo_id)
        files = [downtime_photos.photo_file(row), downtime_photos.photo_file(row, small=True)]
        assert all(path.is_file() for path in files)
        assert added.json()["caption"] == "Burnt heater" and added.json()["width"] == 40

        listed = (await async_client.get(f"{API}/{record_id}")).json()["photos"]
        captioned = await async_client.patch(f"{API}/{record_id}/photos/{photo_id}", json={"caption": "Heater"})
        image = await async_client.get(f"{API}/{record_id}/photos/{photo_id}/image")
        small = await async_client.get(f"{API}/{record_id}/photos/{photo_id}/thumbnail")
        deleted = await async_client.delete(f"{API}/{record_id}/photos/{photo_id}")

        assert [p["id"] for p in listed] == [photo_id]
        assert captioned.json()["caption"] == "Heater"
        assert image.status_code == 200 and image.headers["content-type"] == "image/png"
        assert small.status_code == 200 and small.headers["content-type"] == "image/jpeg"
        assert deleted.status_code == 200
        assert await _photo(on, photo_id) is None
        assert not any(path.exists() for path in files)

    async def test_a_non_picture_is_refused(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        record_id = await _record(on, printer.id)

        response = await _upload(async_client, record_id, b"not a picture at all")

        assert response.status_code == 422

    async def test_the_cap_per_record(self, async_client, on, printer_factory, monkeypatch):
        monkeypatch.setattr(downtime_photos, "MAX_PHOTOS_PER_RECORD", 2)
        printer = await printer_factory(name="A")
        record_id = await _record(on, printer.id)

        first = await _upload(async_client, record_id, _png())
        second = await _upload(async_client, record_id, _png())
        third = await _upload(async_client, record_id, _png())

        assert (first.status_code, second.status_code, third.status_code) == (201, 201, 409)

    async def test_a_closed_store_refuses_an_add(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        record_id = await _record(on, printer.id)
        downtime_photos.photo_writes.closed = True

        response = await _upload(async_client, record_id, _png())

        assert response.status_code == 503
        assert response.json()["detail"] == downtime_photos.RESTORE_CLOSED

    async def test_the_restore_waits_for_the_store(self, monkeypatch):
        from backend.app.api.routes import settings as settings_routes
        from backend.app.services import library_file_photos, library_preview_jobs
        from backend.app.services.library_file_runtime import upload_writes

        async def quiet(seconds: float = 30.0) -> bool:
            return True

        async def never(seconds: float = 30.0) -> bool:
            return False

        monkeypatch.setattr(upload_writes, "quiesce", quiet)
        monkeypatch.setattr(library_file_photos.photo_writes, "quiesce", quiet)
        monkeypatch.setattr(library_preview_jobs, "quiesce_library_previews_for_restore", quiet)
        monkeypatch.setattr(downtime_photos.photo_writes, "quiesce", never)

        with pytest.raises(Exception) as refused:
            await settings_routes._quiesce_library_previews()

        assert getattr(refused.value, "status_code", None) == 409


class TestTheFilesFollowTheCommit:
    async def test_a_rolled_back_forget_keeps_the_files_and_a_committed_one_removes_them(
        self, async_client, on, printer_factory
    ):
        printer = await printer_factory(name="A")
        record_id = await _record(on, printer.id)
        photo_id = (await _upload(async_client, record_id, _png())).json()["id"]
        row = await _photo(on, photo_id)
        files = [downtime_photos.photo_file(row), downtime_photos.photo_file(row, small=True)]

        await downtime_photos.forget_record(on, record_id)
        await on.rollback()
        await downtime_photos.drain()
        assert all(path.is_file() for path in files)
        assert await _photo(on, photo_id) is not None

        await downtime_photos.forget_record(on, record_id)
        await on.commit()
        await downtime_photos.drain()
        assert not any(path.exists() for path in files)
        assert await _photo(on, photo_id) is None

    async def test_deleting_the_record_removes_its_files(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        record_id = await _record(on, printer.id)
        photo_id = (await _upload(async_client, record_id, _png())).json()["id"]
        row = await _photo(on, photo_id)
        files = [downtime_photos.photo_file(row), downtime_photos.photo_file(row, small=True)]

        response = await async_client.delete(f"{API}/{record_id}")
        await downtime_photos.drain()

        assert response.status_code == 200
        assert not any(path.exists() for path in files)


class TestTheMediaToken:
    async def test_an_img_takes_a_media_token_and_the_records_printer_scope(self, async_client, on, farm):  # noqa: F811
        own_record = await _record(on, farm["a"].id)
        other_record = await _record(on, farm["b"].id)
        own = (await _upload(async_client, own_record, _png())).json()["id"]
        other = (await _upload(async_client, other_record, _png())).json()["id"]
        token = await _mint(async_client, farm["alice"]["Authorization"].removeprefix("Bearer "))

        for kind in ("image", "thumbnail"):
            bare = await _raw_get(async_client, f"{API}/{own_record}/photos/{own}/{kind}")
            mine = await _raw_get(async_client, f"{API}/{own_record}/photos/{own}/{kind}?token={token}")
            theirs = await _raw_get(async_client, f"{API}/{other_record}/photos/{other}/{kind}?token={token}")
            crossed = await _raw_get(async_client, f"{API}/{own_record}/photos/{other}/{kind}?token={token}")
            assert bare.status_code == 401, kind
            assert mine.status_code == 200, (kind, mine.text)
            assert theirs.status_code == 404, kind
            assert crossed.status_code == 404, kind


class TestFrames:
    async def test_a_frame_becomes_a_photo_of_its_event(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        found = await downtime_records.open_or_attach(
            on,
            printer.id,
            Trigger(kind="hms", at=datetime(2026, 12, 1, 8, 0), hms_code="0300120000010001", hms_text="Nozzle clog"),
        )
        await on.commit()
        record, event = found

        await downtime_triggers.attach_frame([event.id], _png((64, 48)))
        await downtime_triggers.attach_frame([event.id], None)

        event = await on.scalar(
            select(DowntimeEvent).where(DowntimeEvent.id == event.id).execution_options(populate_existing=True)
        )
        photos = list((await on.execute(select(DowntimePhoto).where(DowntimePhoto.record_id == record.id))).scalars())
        assert len(photos) == 1 and event.photo_id == photos[0].id
        assert photos[0].caption == "0300120000010001 – Nozzle clog"

    async def test_trigger_frames_leave_room_for_a_persons_photos(self, async_client, on, printer_factory, monkeypatch):
        """A record that stays open and keeps collecting new HMS errors stops taking their frames short of the
        cap, so the person's own photos still fit."""
        monkeypatch.setattr(downtime_photos, "MAX_TRIGGER_FRAMES_PER_RECORD", 2)
        printer = await printer_factory(name="A")
        record = None
        for n in range(3):
            record, event = await downtime_records.open_or_attach(
                on,
                printer.id,
                Trigger(kind="hms", at=datetime(2026, 12, 1, 8, n), hms_code=f"03001000000100{n:02d}"),
            )
            await on.commit()
            await downtime_triggers.attach_frame([event.id], _png())

        frames = list((await on.execute(select(DowntimePhoto).where(DowntimePhoto.record_id == record.id))).scalars())
        assert len(frames) == 2
        response = await _upload(async_client, record.id, _png())
        assert response.status_code == 201

    async def test_an_ai_pause_keeps_its_frame(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")

        await downtime_triggers.ai_detected(printer.id, detector="obico", frame=_png())

        event = await on.scalar(select(DowntimeEvent).where(DowntimeEvent.kind == "ai_detection"))
        assert event is not None and event.photo_id is not None
