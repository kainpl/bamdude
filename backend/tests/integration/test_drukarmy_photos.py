"""Photos of a batch (spec drukarmy-shipping, §2).

They are taken when the parcel is packed, often in a flat or at a post office, and go to other people: what
is kept is the picture and nothing of where it was taken. They belong to the order from the moment they are
added, to a report or a test print once it is written, and leave the disk only after the commit that let them
go. The same
tests run on PostgreSQL (``test_drukarmy_photos_postgres.py``).
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image, ImageCms
from sqlalchemy import select, update

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.drukarmy import DrukArmyPhoto, DrukArmyReport, DrukArmySample, DrukArmyTake
from backend.app.models.project import Project
from backend.app.models.user import User
from backend.app.services import backup_files, drukarmy_photos
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, farm, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user
from backend.tests.integration.test_media_token import _mint, _raw_get

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ARRIVED = ("there", "dropped")
ON_ITS_WAY = ("waiting", "asking", "refused")


def picture(size=(60, 40), fmt="JPEG", mode="RGB", color=(200, 10, 10), **how) -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, fmt, **how)
    return buffer.getvalue()


def from_a_phone() -> bytes:
    """3000 × 2000, held upright: red on the left as the sensor saw it, which is the top for a person."""
    image = Image.new("RGB", (3000, 2000), (20, 20, 200))
    image.paste((200, 20, 20), (0, 0, 1500, 2000))
    exif = Image.Exif()
    exif[0x0112] = 6  # turned by 90°
    exif[0x010E] = "SECRET street 1"
    exif.get_ifd(0x8825).update({1: "N", 2: (49.0, 50.0, 12.0), 3: "E", 4: (24.0, 1.0, 30.0)})
    exif.get_ifd(0x8769)[0x927C] = b"SECRET " + picture((160, 120))  # the maker's own preview
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif, xmp=b"<x:xmpmeta>SECRET</x:xmpmeta>", comment=b"SECRET", icc_profile=profile)
    return buffer.getvalue()


class Batch:
    """An order made of a print request, and the photos of what was printed for it."""

    def __init__(self, farm, order: int, take: int):  # noqa: F811
        self.farm, self.client, self.db, self.order, self.take = farm, farm.client, farm.db, order, take

    async def adds(self, content: bytes | None = None, headers=None, order: int | None = None, name="фото.jpg"):
        files = {"file": (name, picture() if content is None else content, "image/jpeg")}
        return await self.client.post(f"{API}/orders/{order or self.order}/photos", files=files, headers=headers)

    async def added(self, content: bytes | None = None) -> int:
        resp = await self.adds(content)
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    async def listed(self) -> list[int]:
        return [photo["id"] for photo in self.farm.said(await self.client.get(f"{API}/orders/{self.order}/photos"))]

    async def row(self, photo_id: int) -> DrukArmyPhoto | None:
        found = await self.farm.all(DrukArmyPhoto, DrukArmyPhoto.id == photo_id)
        await self.db.commit()
        return found[0] if found else None

    async def files(self, *photo_ids: int) -> list[Path]:
        found = []
        for photo_id in photo_ids:
            row = await self.row(photo_id)
            found += [drukarmy_photos.file_of(row), drukarmy_photos.file_of(row, small=True)]
        assert all(path.is_file() for path in found)
        return found

    async def report(self, *photo_ids: int, state: str = "waiting") -> int:
        row = DrukArmyReport(take_id=self.take, quantity=20, method="np", state=state)
        self.db.add(row)
        await self.db.flush()
        await drukarmy_photos.bind(self.db, row.id, photo_ids, self.order)
        number = row.id
        await self.db.commit()
        return number

    async def becomes(self, report: int, state: str) -> None:
        await self.db.execute(update(DrukArmyReport).where(DrukArmyReport.id == report).values(state=state))
        if state == "there":
            await drukarmy_photos.released(self.db, report)
        elif state == "dropped":
            await drukarmy_photos.unbind(self.db, report)
        await self.db.commit()
        await drukarmy_photos.drain()

    async def sample(self, *photo_ids: int, state: str = "waiting") -> int:
        row = DrukArmySample(take_id=self.take, project_id=self.order, state="waiting")
        self.db.add(row)
        await self.db.flush()
        number = row.id
        await drukarmy_photos.take_along(self.db, number, photo_ids, self.order)
        await self.db.execute(update(DrukArmySample).where(DrukArmySample.id == number).values(state=state))
        await self.db.commit()
        return number

    async def goes(self) -> None:
        resp = await self.client.delete(f"/api/v1/projects/{self.order}")
        assert resp.status_code == 200, resp.text
        await drukarmy_photos.drain()


def left() -> list[str]:
    root = drukarmy_photos.photos_root()
    return sorted(path.name for path in root.iterdir()) if root.is_dir() else []


@pytest.fixture
async def batch(farm, tmp_path, monkeypatch):  # noqa: F811
    out = await farm.take(20)
    take = await farm.db.scalar(select(DrukArmyTake.id).where(DrukArmyTake.da_id == out["take_id"]))
    await farm.db.commit()
    monkeypatch.setattr(drukarmy_photos.settings, "base_dir", tmp_path)
    drukarmy_photos.photo_writes.closed = False
    yield Batch(farm, out["project_id"], take)
    await drukarmy_photos.drain()
    drukarmy_photos.photo_writes.closed = False


# --- what is kept ---------------------------------------------------------------------------------


async def test_nothing_says_where_it_was_taken(batch):
    sent = from_a_phone()
    assert sent.count(b"SECRET") == 4 and Image.open(io.BytesIO(sent)).getexif().get_ifd(0x8825)
    full, small = await batch.files(await batch.added(sent))
    for path in (full, small):
        kept = path.read_bytes()
        with Image.open(path) as image:
            assert (image.format, image.mode, len(image.getexif())) == ("JPEG", "RGB", 0)
            assert image.info.get("icc_profile")  # its colours stay what they were
            red, _, blue = image.getpixel((image.width // 2, 5))
            assert red > blue  # upright
        assert not any(trace in kept for trace in (b"SECRET", b"Exif", b"xmpmeta"))
    with Image.open(full) as image, Image.open(small) as copy:
        assert (image.size, copy.size) == ((1333, 2000), (320, 480))


async def test_a_picture_without_a_background_and_a_small_one(batch):
    clear = await batch.files(await batch.added(picture((60, 40), "PNG", "RGBA", (0, 0, 0, 0))))
    await batch.files(await batch.added(picture((60, 40), "WEBP")))
    with Image.open(clear[0]) as image:
        assert (image.format, image.size, image.getpixel((5, 5))) == ("JPEG", (60, 40), (255, 255, 255))


async def test_what_is_not_taken(batch, monkeypatch):
    heic = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64
    enormous = picture((8200, 5000), "PNG", "1", 0)  # 41 megapixels in a few kilobytes
    for content in (heic, picture(fmt="GIF"), b"", from_a_phone()[:2000], enormous):
        resp = await batch.adds(content)
        assert resp.status_code == 422, resp.text
    monkeypatch.setattr(drukarmy_photos, "MAX_PHOTO_BYTES", 100)
    assert (await batch.adds()).status_code == 413
    assert (left(), await batch.listed()) == ([], [])


async def test_thirty_wait_for_a_parcel_at_most(batch, monkeypatch):
    assert drukarmy_photos.MAX_WAITING == 30
    monkeypatch.setattr(drukarmy_photos, "MAX_WAITING", 2)
    first, _ = await batch.added(), await batch.added()
    assert (await batch.adds()).status_code == 409
    await batch.report(first)
    await batch.added()  # one of them is a parcel's now
    assert len(left()) == 6


async def test_the_order_is_gone_while_the_picture_is_read(batch, monkeypatch):
    read = drukarmy_photos._decoded

    async def slowly(*args):
        out = await read(*args)
        await batch.db.execute(update(DrukArmyTake).values(project_id=None))
        await batch.db.commit()
        return out

    monkeypatch.setattr(drukarmy_photos, "_decoded", slowly)
    assert (await batch.adds()).status_code == 404
    assert left() == []


# --- whose they are -------------------------------------------------------------------------------


async def test_they_wait_on_the_order_and_then_belong_to_a_parcel(batch):
    one, two = await batch.added(), await batch.added()
    assert await batch.listed() == [one, two]
    report = await batch.report(two)
    shown = batch.farm.said(await batch.client.get(f"{API}/orders/{batch.order}/photos"))
    assert [(p["id"], p["report_id"], p["removable"]) for p in shown] == [(one, None, True), (two, report, False)]
    assert (shown[0]["name"], shown[0]["width"], shown[0]["height"]) == ("фото.jpg", 60, 40)


async def test_a_photo_is_given_to_one_parcel_of_its_own_order(batch):
    one, two = await batch.added(), await batch.added()
    await batch.report(one)
    row = DrukArmyReport(take_id=batch.take, quantity=1, method="np", state="waiting")
    batch.db.add(row)
    await batch.db.commit()
    number = row.id
    for photos, order in (([one], batch.order), ([two, 999], batch.order), ([two], batch.order + 1)):
        with pytest.raises(HTTPException) as refused:
            await drukarmy_photos.bind(batch.db, number, photos, order)
        assert refused.value.status_code == 404
        await batch.db.rollback()
    assert (await batch.row(two)).report_id is None


async def test_the_photos_of_a_parcel_are_chosen_again_and_given_back(batch):
    one, two, three = await batch.added(), await batch.added(), await batch.added()
    report = await batch.report(one, two)
    await drukarmy_photos.bind(batch.db, report, [two, three], batch.order)
    await batch.db.commit()
    assert [(await batch.row(photo)).report_id for photo in (one, two, three)] == [None, report, report]
    await drukarmy_photos.unbind(batch.db, report)
    await batch.db.commit()
    assert [(await batch.row(photo)).report_id for photo in (one, two, three)] == [None, None, None]


async def test_a_sample_takes_only_free_photos_of_its_order(batch):
    one, two, of_a_report = await batch.added(), await batch.added(), await batch.added()
    await batch.report(of_a_report)
    sample = await batch.sample(one, state="ended")
    other = await batch.sample(two)
    assert [photo.id for photo in await drukarmy_photos.of_sample(batch.db, sample)] == [one]
    free = await batch.added()
    for photos, order in (([of_a_report], batch.order), ([free, one], batch.order), ([free], batch.order + 1)):
        with pytest.raises(HTTPException) as refused:
            await drukarmy_photos.take_along(batch.db, other, photos, order)
        assert refused.value.status_code == 404
        await batch.db.rollback()
    assert ((await batch.row(free)).sample_id, (await batch.row(two)).sample_id) == (None, other)


async def test_the_files_of_a_sample_are_chosen_again(batch):
    """What is there already stays with it; what was not sent yet may be left out, and is free again."""
    there, left_out, kept, new = [await batch.added() for _ in range(4)]
    sample = await batch.sample(there, left_out, kept)
    await drukarmy_photos.mark_arrived(batch.db, [there])
    await drukarmy_photos.take_along(batch.db, sample, [kept, new], batch.order)
    await batch.db.commit()
    rows = {photo: await batch.row(photo) for photo in (there, left_out, kept, new)}
    assert {photo: (row.sample_id, row.arrived) for photo, row in rows.items()} == {
        there: (sample, True),
        left_out: (None, False),
        kept: (sample, False),
        new: (sample, False),
    }
    await drukarmy_photos.set_free(batch.db, sample)
    await batch.db.commit()
    assert [(await batch.row(photo)).sample_id for photo in (there, kept, new)] == [sample, None, None]


async def test_a_report_takes_no_photo_of_a_sample_and_no_video(batch):
    of_a_sample, video = await batch.added(), await batch.added()
    await batch.sample(of_a_sample, state="ended")
    await batch.db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id == video).values(video="ready", seconds=3))
    await batch.db.commit()
    for photo in (of_a_sample, video):
        with pytest.raises(HTTPException) as refused:
            await batch.report(photo)
        assert refused.value.status_code == 404
        await batch.db.rollback()


async def test_free_ones_are_counted_apart(batch, monkeypatch):
    monkeypatch.setattr(drukarmy_photos, "MAX_WAITING", 2)
    one, two = await batch.added(), await batch.added()
    await batch.sample(one, state="ended")
    await batch.added()
    assert (await batch.adds()).status_code == 409
    await batch.db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id == two).values(video="processing"))
    await batch.db.commit()
    await batch.added()  # a video is no photo


async def test_whose_it_is_is_shown(batch):
    free, mine, of_a_report = await batch.added(), await batch.added(), await batch.added()
    report, sample = await batch.report(of_a_report), await batch.sample(mine)
    await drukarmy_photos.mark_arrived(batch.db, [mine])
    await batch.db.execute(
        update(DrukArmyPhoto).where(DrukArmyPhoto.id == free).values(video="failed", seconds=42, failure="Broken")
    )
    await batch.db.commit()
    shown = batch.farm.said(await batch.client.get(f"{API}/orders/{batch.order}/photos"))
    assert [(p["id"], p["report_id"], p["sample_id"], p["arrived"], p["removable"]) for p in shown] == [
        (free, None, None, False, True),
        (mine, None, sample, True, False),
        (of_a_report, report, None, False, False),
    ]
    video = {"state": "failed", "seconds": 42, "percent": None, "failure": "Broken"}
    assert [p["video"] for p in shown] == [video, None, None]


async def test_an_ordinary_order_has_none(batch):
    order = Project(name="п", status="active")
    batch.db.add(order)
    await batch.db.commit()
    assert (await batch.adds(order=order.id)).status_code == 404
    assert (await batch.client.get(f"{API}/orders/{order.id}/photos")).json() == []


# --- who may --------------------------------------------------------------------------------------


async def test_who_may_see_and_who_may_change(batch):
    photo = await batch.added()
    reader, _ = await _make_user(batch.client, username="reader", permissions=["orders:read"])
    editor, _ = await _make_user(batch.client, username="editor", permissions=["orders:read", "orders:update"])
    shipper, _ = await _make_user(
        batch.client, username="shipper", permissions=["orders:read", "orders:update", "stock:move"]
    )
    stranger, _ = await _make_user(batch.client, username="stranger", permissions=["stock:move", "orders:update"])
    path = f"{API}/orders/{batch.order}/photos"
    assert [(await batch.client.get(path, headers=who)).status_code for who in (reader, stranger)] == [200, 403]
    for who in (reader, stranger):
        assert (await batch.adds(headers=who)).status_code == 403
        assert (await batch.client.delete(f"{API}/photos/{photo}", headers=who)).status_code == 403
    # Whoever keeps the order may, not only who took the request: a picture moves no stock.
    for who in (editor, shipper):
        photo = (await batch.adds(headers=who)).json()["id"]
        assert (await batch.client.delete(f"{API}/photos/{photo}", headers=who)).status_code == 204


async def test_a_key_may_not(batch):
    photo = await batch.added()
    raw, hashed, prefix = generate_api_key()
    me = await batch.db.scalar(select(User).where(User.username == "test_admin"))
    owner = {"user_id": me.id, "owner_identity": me.account_identity, "contract_version": 1}
    rights = {"can_access_cloud": True, "can_read_status": True, "can_control_printer": True}
    batch.db.add(APIKey(name="k", key_hash=hashed, key_prefix=prefix, enabled=True, **owner, **rights))
    await batch.db.commit()
    path = f"{API}/orders/{batch.order}/photos"
    asked = [("GET", path), ("POST", path), ("GET", f"{API}/photos/{photo}"), ("DELETE", f"{API}/photos/{photo}")]
    for method, url in asked:
        files = {"file": ("a.jpg", picture(), "image/jpeg")} if method == "POST" else None
        request = batch.client.build_request(method, url, files=files)
        request.headers.pop("Authorization", None)
        request.headers["X-API-Key"] = raw
        assert (await batch.client.send(request)).status_code == 403, (method, url)


async def test_a_picture_takes_a_media_token(batch):
    photo = await batch.added(picture((900, 600)))
    reader, _ = await _make_user(batch.client, username="reader", permissions=["orders:read"])
    stranger, _ = await _make_user(batch.client, username="stranger", permissions=["archives:read_all"])
    token, other = [
        await _mint(batch.client, who["Authorization"].removeprefix("Bearer ")) for who in (reader, stranger)
    ]
    path = f"{API}/photos/{photo}"
    assert (await _raw_get(batch.client, path)).status_code == 401
    assert (await _raw_get(batch.client, f"{path}?token={other}")).status_code == 403
    widths = []
    for query in ("", "&small=true"):
        resp = await _raw_get(batch.client, f"{path}?token={token}{query}")
        assert (resp.status_code, resp.headers["content-type"]) == (200, "image/jpeg")
        assert "private" in resp.headers["cache-control"]
        widths.append(Image.open(io.BytesIO(resp.content)).width)
    assert widths == [900, 480]
    assert (await _raw_get(batch.client, f"{API}/photos/999?token={token}")).status_code == 404


# --- when they go ---------------------------------------------------------------------------------


@pytest.mark.parametrize("state", [None, *ARRIVED])
async def test_a_photo_nobody_waits_for_is_deleted(batch, state):
    photo = await batch.added()
    if state:
        await batch.report(photo, state=state)
    files = await batch.files(photo)
    assert (await batch.client.delete(f"{API}/photos/{photo}")).status_code == 204
    assert (await batch.row(photo), [path for path in files if path.exists()]) == (None, [])
    assert (await batch.client.delete(f"{API}/photos/{photo}")).status_code == 404


@pytest.mark.parametrize("state", ON_ITS_WAY)
async def test_a_photo_of_a_report_that_has_not_arrived_stays(batch, state):
    photo = await batch.added()
    await batch.report(photo, state=state)
    assert (await batch.client.delete(f"{API}/photos/{photo}")).status_code == 409
    await batch.files(photo)


@pytest.mark.parametrize(("state", "status"), [("waiting", 409), ("refused", 409), ("there", 204), ("ended", 204)])
async def test_what_of_a_sample_may_be_deleted(batch, state, status):
    photo = await batch.added()
    await batch.sample(photo, state=state)
    files = await batch.files(photo)
    assert (await batch.client.delete(f"{API}/photos/{photo}")).status_code == status
    assert [path.exists() for path in files] == [status == 409] * 2


async def test_a_deleted_order_takes_its_samples_along(batch):
    sent, waiting, of_a_report = [await batch.added() for _ in range(3)]
    await batch.sample(sent, state="ended")
    await batch.sample(waiting)
    await batch.report(of_a_report)
    gone, kept = await batch.files(sent, waiting), await batch.files(of_a_report)
    await batch.goes()
    assert not any(path.exists() for path in gone) and all(path.exists() for path in kept)
    assert await batch.farm.all(DrukArmySample) == []
    assert (await batch.row(sent), await batch.row(waiting)) == (None, None)


async def test_an_order_takes_its_photos_with_it(batch):
    free, sent, waiting = [await batch.added() for _ in range(3)]
    await batch.report(sent, state="there")
    report = await batch.report(waiting)
    gone, kept = await batch.files(free, sent), await batch.files(waiting)
    await batch.goes()
    assert not any(path.exists() for path in gone)
    assert all(path.exists() for path in kept)
    row = await batch.row(waiting)
    assert (row.project_id, row.report_id) == (None, report)
    token = await _mint(batch.client)
    # The order is gone, and with it the page it was shown on.
    assert (await _raw_get(batch.client, f"{API}/photos/{waiting}?token={token}")).status_code == 404
    await batch.becomes(report, "asking")
    assert all(path.exists() for path in kept)
    await batch.becomes(report, "there")
    assert (left(), await batch.row(waiting)) == ([], None)


async def test_a_report_given_up_lets_its_photos_go(batch):
    here = await batch.added()
    report = await batch.report(here)
    await batch.becomes(report, "dropped")
    assert (await batch.row(here)).report_id is None  # offered again
    report = await batch.report(here)
    await batch.goes()
    assert len(left()) == 2
    await batch.becomes(report, "dropped")
    assert (left(), await batch.row(here)) == ([], None)


async def test_a_report_that_arrived_leaves_its_photos_with_the_order(batch):
    photo = await batch.added()
    report = await batch.report(photo)
    await batch.becomes(report, "there")
    await batch.files(photo)


async def test_a_delete_that_is_taken_back_removes_nothing(batch):
    photo = await batch.added()
    files = await batch.files(photo)

    async def the_rest() -> None:
        await batch.db.execute(update(Project).where(Project.id == batch.order).values(notes="п"))

    await the_rest()
    async with batch.db.begin_nested():
        await drukarmy_photos.forget_project(batch.db, batch.order)
    await batch.db.rollback()
    await drukarmy_photos.drain()
    assert all(path.exists() for path in files) and await batch.row(photo) is not None
    await the_rest()
    nested = await batch.db.begin_nested()
    await drukarmy_photos.forget_project(batch.db, batch.order)
    await nested.rollback()
    await batch.db.commit()
    await drukarmy_photos.drain()
    assert all(path.exists() for path in files) and await batch.row(photo) is not None


async def test_the_account_that_added_it_is_deleted(batch):
    shipper, number = await _make_user(
        batch.client, username="shipper", permissions=["orders:read", "orders:update", "stock:move"]
    )
    photo = (await batch.adds(headers=shipper)).json()["id"]
    assert (await batch.row(photo)).uploaded_by_id == number
    resp = await batch.client.delete(f"/api/v1/users/{number}?delete_items=true")
    assert resp.status_code == 200, resp.text
    assert (await batch.row(photo)).uploaded_by_id is None
    await batch.files(photo)


# --- a backup and a restore -----------------------------------------------------------------------


async def test_a_backup_carries_them(batch, tmp_path):
    files = await batch.files(await batch.added())
    names = ("archive", "library", "plate_calibration", "projects", "products")
    where = SimpleNamespace(base_dir=tmp_path, **{f"{name}_dir": tmp_path / name for name in names})
    staging = tmp_path / "staging"
    staging.mkdir()
    backup_files.stage_files(where, tmp_path, staging)
    copied = staging / "drukarmy_photos"
    assert sorted(path.name for path in copied.iterdir()) == sorted(path.name for path in files)


async def test_a_restore_closes_the_store(batch):
    photo = await batch.added()
    assert await drukarmy_photos.photo_writes.quiesce(1)
    assert (await batch.adds()).status_code == 503
    assert (await batch.client.delete(f"{API}/photos/{photo}")).status_code == 503
    # An order deleted by who was already in: its files are the restore's to replace.
    await batch.goes()
    assert len(left()) == 2
    drukarmy_photos.photo_writes.reopen()
    assert not drukarmy_photos.photo_writes.closed


async def test_a_restore_waits_for_the_store(batch, monkeypatch):
    from backend.app.api.routes import settings as settings_routes

    async with drukarmy_photos.photo_writes.admit():
        quiesce = drukarmy_photos.photo_writes.quiesce
        monkeypatch.setattr(drukarmy_photos.photo_writes, "quiesce", lambda: quiesce(0.05))
        with pytest.raises(HTTPException) as refused:
            await settings_routes._quiesce_library_previews()
    assert (refused.value.status_code, "PrintArmy" in refused.value.detail) == (409, True)
