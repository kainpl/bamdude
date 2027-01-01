"""A video of a test print (spec drukarmy-quality, §1а).

A telephone writes the place into it, and often in a format the curator's browser does not play: what was sent is
never kept nor sent on. It is made an ordinary MP4 beside the prints, one at a time for the whole server, and its
test print waits for it. The clips are made by ffmpeg itself. The same tests run on PostgreSQL
(``test_drukarmy_videos_postgres.py``).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import threading
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select, update

from backend.app.core import database
from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.drukarmy import DrukArmyPhoto, DrukArmyTake
from backend.app.models.user import User
from backend.app.services import drukarmy_photos, drukarmy_samples, drukarmy_videos, media_child
from backend.app.services.drukarmy_videos import videos
from backend.app.services.encoder_slot import encoder_slot
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_news import template  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_photos import left, picture
from backend.tests.integration.test_drukarmy_reports import ships  # noqa: F401
from backend.tests.integration.test_drukarmy_samples import Samples, s  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, farm, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user
from backend.tests.integration.test_media_token import _mint, _raw_get

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg / ffprobe are not installed"),
]

_SECRETS = (b"SECRET", b"+50.4501", b"2026-12-30")
_RUNS = "import time; print('out_time_us=600000', flush=True); time.sleep(60)"


def _ffmpeg(*argv: str | Path) -> bool:
    done = subprocess.run([FFMPEG, "-y", "-v", "error", *map(str, argv)], capture_output=True, timeout=120)
    return done.returncode == 0


def _clip(path: Path, *more: str, size: str = "320x240", seconds: float = 1.0, rate: int = 10, sound=False) -> Path:
    source = ["-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate={rate}"]
    source += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"] if sound else []
    assert _ffmpeg(*source, *(more or ("-c:v", "libx264", "-preset", "ultrafast")), path)
    return path


@pytest.fixture(scope="module")
def clips(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("clips")
    flat = root / "flat.mov"
    # Without threads of its own: libx265's pools have hung on a busy computer.
    threads = ("-x265-params", "pools=none:frame-threads=1")
    codec = ("libx265", *threads, "-tag:v", "hvc1") if _has_encoder("libx265") else ("libx264",)
    more = ("-c:v", *codec, "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac")
    _clip(flat, *more, size="1920x1080", seconds=1.5, rate=60, sound=True)
    phone = root / "phone.mov"
    said = ["-metadata", "location=+50.4501+030.5234/", "-metadata", "com.apple.quicktime.model=SECRET phone"]
    said += ["-metadata", "com.apple.quicktime.location.ISO6709=+50.4501+030.5234+100/"]
    said += ["-metadata", "creation_time=2026-12-30T10:00:00Z", "-metadata:s:v", "creation_time=2026-12-30T10:00:00Z"]
    said += ["-metadata:s:v", "handler_name=SECRET", "-metadata:s:a", "handler_name=SECRET"]
    said += ["-movflags", "use_metadata_tags", "-c", "copy"]
    held_upright = ("-display_rotation", "90", "-i", flat, *said, phone)
    assert _ffmpeg(*held_upright) or _ffmpeg("-i", flat, "-metadata:s:v", "rotate=90", *said, phone)
    return {
        "phone": phone,
        "plain": _clip(root / "plain.mp4"),
        "long": _clip(root / "long.mp4", size="32x32", seconds=181, rate=1),
        "sound": _clip(root / "sound.mp4", "-map", "1", "-c:a", "aac", sound=True),
    }


def _has_encoder(name: str) -> bool:
    said = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, timeout=60, text=True).stdout
    return f" {name} " in said


def _probed(path: Path) -> dict:
    said = ["-show_streams", "-show_format", "-of", "json", str(path)]
    done = subprocess.run([FFPROBE, "-v", "error", *said], capture_output=True, timeout=60, check=True)
    return json.loads(done.stdout)


class Shop:
    """A person who shows a test print, and the folder their videos come into."""

    def __init__(self, s: Samples, clips: dict[str, Path]):  # noqa: F811
        self.s, self.clips, self.client, self.db = s, clips, s.farm.client, s.db

    async def adds(self, clip: str | bytes | AsyncIterator[bytes] = "plain", *, headers=None, name="Моє відео.mov"):
        content = self.clips[clip].read_bytes() if isinstance(clip, str) else clip
        door = f"{API}/orders/{self.s.project}/videos"
        return await self.client.post(door, params={"name": name}, content=content, headers=headers)

    async def added(self, clip: str | bytes = "plain") -> int:
        resp = await self.adds(clip)
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    async def made(self) -> None:
        """Every video is made, or is not, and what waited for it has gone."""
        async with asyncio.timeout(60):
            while drukarmy_photos.making:
                await asyncio.sleep(0.05)
        await self.s.runs()

    async def video(self, clip: str | bytes = "plain") -> DrukArmyPhoto:
        number = await self.added(clip)
        await self.made()
        return await self.row(number)

    async def row(self, number: int) -> DrukArmyPhoto | None:
        found = await self.s.farm.all(DrukArmyPhoto, DrukArmyPhoto.id == number)
        await self.db.commit()
        return found[0] if found else None

    async def shown(self, number: int) -> dict:
        """What the page is told of it."""
        said = self.s.farm.said(await self.client.get(f"{API}/orders/{self.s.project}/photos"))
        return next(photo for photo in said if photo["id"] == number)["video"]

    async def deletes(self, number: int) -> int:
        return (await asyncio.wait_for(self.client.delete(f"{API}/photos/{number}"), 20)).status_code


def received() -> list[str]:
    root = drukarmy_videos.received_root()
    return sorted(path.name for path in root.iterdir()) if root.is_dir() else []


@pytest.fixture
async def shop(s, clips) -> AsyncIterator[Shop]:  # noqa: F811
    videos.closed = False
    encoder_slot.reset()
    yield Shop(s, clips)
    await videos.stop()
    videos.closed = False
    encoder_slot.reset()
    await drukarmy_photos.drain()
    assert media_child.live() == 0


@pytest.fixture
def slow(monkeypatch) -> asyncio.Event:
    """An encoder that has done some of it and goes on for a minute; the event – it is under way."""
    return _slowly(monkeypatch)


def _slowly(patch) -> asyncio.Event:
    under_way = asyncio.Event()

    def command(*_):
        under_way.set()
        return [sys.executable, "-c", _RUNS]

    patch.setattr(drukarmy_videos, "_command", command)
    return under_way


# --- what is kept ------------------------------------------------------------------------------------


async def test_a_phones_video(shop):
    sent = shop.clips["phone"].read_bytes()
    assert all(trace in sent for trace in _SECRETS)
    resp = await shop.adds("phone")
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert (out["name"], out["video"]["state"], out["video"]["seconds"]) == ("Моє відео.mov", "processing", 2)
    assert (out["width"], out["height"]) == (720, 1280)
    await shop.made()
    row = await shop.row(out["id"])
    assert (row.video, row.seconds, row.failure, row.width, row.height) == ("ready", 2, None, 720, 1280)
    kept, small = drukarmy_photos.file_of(row), drukarmy_photos.file_of(row, small=True)
    found = _probed(kept)
    picture_of, sound = found["streams"]
    assert (picture_of["codec_name"], picture_of["pix_fmt"], sound["codec_name"]) == ("h264", "yuv420p", "aac")
    assert (picture_of["width"], picture_of["height"], picture_of["avg_frame_rate"]) == (720, 1280, "30/1")
    assert not any("rotation" in part for part in picture_of.get("side_data_list", []))
    content = kept.read_bytes()
    assert not any(trace in content for trace in _SECRETS)
    said = json.dumps([found["format"].get("tags"), picture_of.get("tags"), sound.get("tags")])
    assert not any(word in said for word in ("location", "creation_time", "model", "SECRET"))
    with Image.open(small) as image:
        assert (image.format, image.size) == ("JPEG", (270, 480))
    assert (received(), left()) == ([], sorted([kept.name, small.name]))


async def test_without_sound_and_upright(shop):
    row = await shop.video()
    (only,) = _probed(drukarmy_photos.file_of(row))["streams"]
    assert (only["codec_type"], only["width"], only["height"], only["avg_frame_rate"]) == ("video", 320, 240, "10/1")


async def test_one_that_does_not_say_how_long_it_is(shop, tmp_path):
    """A browser's own recording."""
    clip = tmp_path / "recording.webm"
    with clip.open("wb") as out:
        argv = [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=64x64:rate=5"]
        argv += ["-c:v", "libvpx", "-f", "webm", "-live", "1", "-"]
        assert subprocess.run(argv, stdout=out, timeout=60).returncode == 0
    assert "duration" not in _probed(clip)["format"]
    row = await shop.video(clip.read_bytes())
    assert (row.video, row.seconds) == ("ready", 2)


# --- what is not ---------------------------------------------------------------------------------------


async def test_what_is_not_taken(shop, monkeypatch):
    playlist = b"#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/a.ts\n#EXT-X-ENDLIST\n"
    listed = b"ffconcat version 1.0\nfile plain.mp4\n"  # a list of other files, and that one is there
    drukarmy_videos.received_root().mkdir()
    beside = shutil.copy(shop.clips["plain"], drukarmy_videos.received_root())
    codes = []
    for clip in ("long", b"text", b"", playlist, listed, picture(), "sound"):
        resp = await shop.adds(clip)
        codes.append((resp.status_code, resp.json()["detail"]["error"]))
    unreadable = (422, "drukarmy_video_unreadable")
    assert codes == [(422, "drukarmy_video_long")] + [unreadable] * 6
    assert (received(), left()) == (["plain.mp4"], [])
    Path(beside).unlink()

    monkeypatch.setattr(drukarmy_videos, "MAX_BYTES", 100_000)
    read = []

    async def much():
        for _ in range(100):
            read.append(1)
            yield b"x" * 10_000

    said = await shop.adds(b"x" * 100_001)  # its length says it all
    assert (said.status_code, received()) == (413, [])
    assert (await shop.adds(much())).status_code == 413  # one that does not say how long it is
    assert (len(read) < 15, received()) == (True, [])


async def test_no_room_on_the_disk(shop, monkeypatch):
    monkeypatch.setattr(drukarmy_videos, "_free_bytes", lambda: 10_000)
    resp = await shop.adds()
    assert (resp.status_code, resp.json()["detail"]["error"], received()) == (507, "drukarmy_video_no_room", [])


async def test_room_for_three(shop, slow):
    numbers = [await shop.added() for _ in range(3)]
    resp = await shop.adds()
    assert (resp.status_code, "3" in resp.text, len(received())) == (409, True, 3)
    assert (await shop.s.farm.client.get(f"{API}/orders/{shop.s.project}/photos")).status_code == 200
    assert await shop.deletes(numbers[0]) == 204
    assert (await shop.adds()).status_code == 201


@pytest.mark.parametrize("state", ["accepted", "completed", "canceled", None])
async def test_only_while_a_curator_waits(shop, state):
    if state is None:
        await shop.s.becomes("completed")
    else:
        await shop.db.execute(update(DrukArmyTake).values(da_state=state))
        await shop.db.commit()
    resp = await shop.adds()
    assert (resp.status_code, resp.json()["detail"]["error"]) == (409, "drukarmy_sample_not_needed")
    assert (received(), (await shop.client.get(f"{API}/orders/{shop.s.project}/photos")).json()) == ([], [])


async def test_no_ffmpeg(shop, monkeypatch):
    monkeypatch.setattr(drukarmy_videos, "get_ffmpeg_path", lambda: None)
    resp = await shop.adds()
    assert (resp.status_code, resp.json()["detail"]["error"]) == (503, "drukarmy_video_unavailable")
    assert len(await shop.s.photos(1)) == 1


async def test_who_may(shop):
    """Whoever keeps the order; never an API key."""
    may, _ = await _make_user(shop.client, username="keeper", permissions=["orders:read", "orders:update"])
    sees, _ = await _make_user(shop.client, username="reader", permissions=["orders:read"])
    assert [(await shop.adds(headers=headers)).status_code for headers in (may, sees)] == [201, 403]
    raw, hashed, prefix = generate_api_key()
    me = await shop.db.scalar(select(User).where(User.username == "test_admin"))
    owner = {"user_id": me.id, "owner_identity": me.account_identity, "contract_version": 1}
    rights = {"can_access_cloud": True, "can_read_status": True, "can_control_printer": True}
    shop.db.add(APIKey(name="k", key_hash=hashed, key_prefix=prefix, enabled=True, **owner, **rights))
    await shop.db.commit()
    request = shop.client.build_request("POST", f"{API}/orders/{shop.s.project}/videos", content=b"x")
    request.headers.pop("Authorization", None)
    request.headers["X-API-Key"] = raw
    assert (await shop.client.send(request)).status_code == 403
    shop.s.project = 10**6
    assert (await shop.adds()).status_code == 404


# --- it is made --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("why", ["broken", "full", "hangs", "not there"])
async def test_it_failed(shop, monkeypatch, why):
    child = {
        "broken": "import sys; sys.exit('moov atom not found')",
        "full": "import sys; sys.exit('av_interleaved_write_frame(): No space left on device')",
        "hangs": "import time; time.sleep(60)",
    }.get(why)
    monkeypatch.setattr(drukarmy_videos, "IDLE_SECONDS", 1)
    argv = [sys.executable, "-c", child] if child else ["no-such-program"]
    monkeypatch.setattr(drukarmy_videos, "_command", lambda *_: argv)
    number = await shop.added()
    photos = await shop.s.photos(2)
    await shop.s.presses_sample([*photos, number])
    await shop.made()
    row = await shop.row(number)
    assert (row.video, row.failure is not None, received()) == ("failed", True, [])
    assert ("no room" in row.failure, "too long" in row.failure) == (why == "full", why == "hangs")
    said = await shop.shown(number)
    assert said["failure"] not in (None, row.failure)  # in the person's own language
    assert (await shop.s.last()).state == "refused"
    await drukarmy_samples.drop(shop.db, shop.s.sample)
    assert (await shop.deletes(number), await shop.row(number)) == (204, None)


async def test_its_sample_goes_when_it_is_ready(shop, monkeypatch):
    ticket = await encoder_slot.acquire()
    number = await shop.added()
    await shop.s.shows([*await shop.s.photos(2), number])
    assert (shop.s.names(), (await shop.s.last()).state) == ([], "waiting")
    encoder_slot.release(ticket)
    await shop.made()
    assert (len(shop.s.names()), await shop.s.verdicts()) == (3, [("there", None)])
    assert shop.s.there.file_posts[0][2] == "video/mp4"


async def test_one_encoder(shop):
    """It waits behind a timelapse, and the next one waits behind it."""
    ticket = await encoder_slot.acquire()
    first, second = await shop.added(), await shop.added()
    async with asyncio.timeout(20):
        while encoder_slot.waiting() < 2:
            await asyncio.sleep(0.05)
    assert (await shop.shown(first))["percent"] is None
    encoder_slot.release(ticket)
    await shop.made()
    assert [(await shop.row(number)).video for number in (first, second)] == ["ready"] * 2
    assert not encoder_slot.busy


async def test_how_much_of_it_is_made(shop, slow):
    number = await shop.added()
    async with asyncio.timeout(20):
        await slow.wait()
        while (said := await shop.shown(number))["percent"] is None:
            await asyncio.sleep(0.05)
    assert (said["state"], said["percent"]) == ("processing", 60)


async def test_it_is_played_by_parts(shop):
    number = (await shop.video()).id
    door = f"{API}/photos/{number}"
    token = await _mint(shop.client)
    request = shop.client.build_request("GET", f"{door}?token={token}", headers={"Range": "bytes=0-99"})
    request.headers.pop("Authorization", None)
    part = await shop.client.send(request)
    assert (part.status_code, len(part.content), part.headers["content-type"]) == (206, 100, "video/mp4")
    small = await _raw_get(shop.client, f"{door}?small=true&token={token}")
    assert (small.status_code, small.headers["content-type"]) == (200, "image/jpeg")
    assert (await _raw_get(shop.client, door)).status_code == 401


# --- it stops ---------------------------------------------------------------------------------------------------


async def test_deleted_in_the_middle(shop, slow):
    number = await shop.added()
    await asyncio.wait_for(slow.wait(), 20)
    photos = await shop.s.photos(2)
    await shop.s.presses_sample([*photos, number])
    assert await shop.deletes(number) == 409
    await drukarmy_samples.drop(shop.db, shop.s.sample)
    assert await shop.deletes(number) == 204
    assert (media_child.live(), received(), await shop.row(number)) == (0, [], None)
    assert not encoder_slot.busy


async def test_an_order_deleted_in_the_middle(shop, slow):
    number = await shop.added()
    await asyncio.wait_for(slow.wait(), 20)
    gone = await shop.client.delete(f"/api/v1/projects/{shop.s.project}")
    assert gone.status_code == 200, gone.text
    await drukarmy_photos.drain()
    assert (media_child.live(), received(), left(), await shop.row(number)) == (0, [], [], None)


async def test_an_order_deleted_at_the_very_end(shop, monkeypatch):
    """Its files are in their place already, and the row they were made for is gone."""
    moved, goes_on, move = asyncio.Event(), asyncio.Event(), drukarmy_videos._moved

    async def slowly(*said):
        await move(*said)
        moved.set()
        await goes_on.wait()

    monkeypatch.setattr(drukarmy_videos, "_moved", slowly)
    number = await shop.added()
    await asyncio.wait_for(moved.wait(), 60)
    assert len(left()) == 2
    going = asyncio.create_task(shop.client.delete(f"/api/v1/projects/{shop.s.project}"))
    await asyncio.wait({going}, timeout=20)
    assert going.result().status_code == 200
    goes_on.set()
    await shop.made()
    await drukarmy_photos.drain()
    assert (received(), left(), await shop.row(number)) == ([], [], None)


@pytest.mark.parametrize("kept", [True, False])
async def test_a_restart_in_the_middle(shop, monkeypatch, kept):
    with monkeypatch.context() as patch:
        under_way, number = _slowly(patch), await shop.added()
        await asyncio.wait_for(under_way.wait(), 20)
        await videos.stop()
    assert ((await shop.row(number)).video, len(received()), media_child.live()) == ("processing", 1, 0)
    assert (await shop.adds()).status_code == 503
    root = drukarmy_videos.received_root()
    (root / "0123.part").write_bytes(b"of one that did not arrive")
    if not kept:
        (root / received()[1]).unlink()
    await videos.start()
    await shop.made()
    row = await shop.row(number)
    assert (row.video, received()) == ("ready" if kept else "failed", [])
    assert kept or "again" in row.failure


async def test_a_restore(shop, slow, monkeypatch):
    """No child is left, and what was being made begins anew."""
    from backend.app.api.routes import settings as settings_routes

    number = await shop.added()
    await asyncio.wait_for(slow.wait(), 20)
    assert await videos.quiesce_for_restore(20) is True
    assert (media_child.live(), (await shop.row(number)).video, len(received())) == (0, "processing", 1)
    assert (await shop.adds()).status_code == 503

    async def still(*_):
        return False

    monkeypatch.setattr(videos, "quiesce_for_restore", still)
    with pytest.raises(HTTPException) as refused:
        await settings_routes._quiesce_library_previews()
    assert (refused.value.status_code, "PrintArmy" in refused.value.detail) == (409, True)
    drukarmy_photos.photo_writes.closed = False


async def test_a_restore_while_one_is_coming(shop):
    """A telephone sends it for minutes: the restore does not wait for the rest."""
    began, goes_on = asyncio.Event(), asyncio.Event()

    async def body():
        yield b"x" * 100
        began.set()
        await goes_on.wait()
        yield b"x"

    adding = asyncio.create_task(shop.adds(body()))
    await asyncio.wait_for(began.wait(), 20)
    assert await videos.quiesce_for_restore(20) is True
    resp = await asyncio.wait_for(adding, 20)
    goes_on.set()
    assert (resp.status_code, received()) == (503, [])


async def test_the_encoder_does_not_end(shop, monkeypatch, slow):
    """Nothing starts beside it, and a restore is not let in."""
    run = media_child.run

    async def runs(argv, *, on_unreaped=None, **how):
        result = await run(argv, **how)
        if on_unreaped is None:
            return result
        on_unreaped(threading.Event())
        return media_child.ChildResult(media_child.UNREAPED, elapsed=result.elapsed)

    monkeypatch.setattr(media_child, "run", runs)
    await shop.added()
    await asyncio.wait_for(slow.wait(), 20)
    assert await videos.quiesce_for_restore(20) is False
    assert encoder_slot.busy
    videos._unended.clear()


async def test_what_became_of_it_is_not_written(shop, monkeypatch):
    """The database does not answer: it is made again at the next start."""

    class Broken:
        async def __aenter__(self):
            raise RuntimeError("the database is away")

        async def __aexit__(self, *_):
            pass

    with monkeypatch.context() as patch:
        number = await shop.added()
        patch.setattr(database, "async_session", lambda: Broken())
        async with asyncio.timeout(60):
            while drukarmy_photos.making:
                await asyncio.sleep(0.05)
    assert ((await shop.row(number)).video, len(received())) == ("processing", 1)
    await videos.start()
    await shop.made()
    assert ((await shop.row(number)).video, received(), len(left())) == ("ready", [], 2)


async def test_nothing_of_it_is_in_the_log(shop, caplog):
    caplog.set_level("DEBUG", "backend.app.services")
    await shop.made()
    resp = await shop.adds("phone", name="SECRET street 1.mov")
    await shop.made()
    assert (resp.status_code, "SECRET" in caplog.text, "drukarmy-video-in" in caplog.text) == (201, False, False)
