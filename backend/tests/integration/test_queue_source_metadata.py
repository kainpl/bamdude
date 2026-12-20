"""A captured queue source knows its plates (spec library-file-new-version r3, §3).

The plan counts a queued job by the bytes it will print, so the source carries the file's metadata as the
library extractor reads it. Written only by ``services/queue_sources.py``: copied at publication from a library
row (or a previous-version record) holding the same bytes, otherwise read in the background, off the loop.
"""

from __future__ import annotations

import hashlib
import re
import time
import zipfile
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import database
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.queue_source import FORMAT_3MF, STATE_DELETING, QueueSource
from backend.app.services import queue_sources
from backend.app.services.library_file_preparation import EXTRACTION_KEY, EXTRACTION_VERSION

pytestmark = pytest.mark.integration

PLATES = [{"index": 1, "objects": [{"name": "lid"}, {"name": "lid"}]}]


@pytest.fixture(autouse=True)
def clean_spool_state():
    queue_sources._reset_state()
    yield
    deadline = time.monotonic() + 10
    while queue_sources.active_captures() and time.monotonic() < deadline:  # pragma: no cover - drain
        time.sleep(0.01)
    queue_sources._reset_state()


@pytest.fixture
def sessions(test_engine, monkeypatch):
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    return factory


def make_3mf(path: Path, payload: bytes = b"<model/>") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("3D/3dmodel.model", payload)
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def publish(sessions, path: Path) -> QueueSource:
    receipt = await queue_sources.capture(
        queue_sources.CaptureRequest(path=path, format=FORMAT_3MF, display_filename=path.name)
    )

    async def attach(session: AsyncSession, source: QueueSource) -> None:
        return None

    return await queue_sources.publish(receipt, attach, session_factory=sessions)


async def a_library_row(sessions, path: Path, sha: str, meta: dict) -> LibraryFile:
    async with sessions() as db:
        row = LibraryFile(
            filename=path.name,
            file_path=str(path),
            file_type="3mf",
            file_size=path.stat().st_size,
            file_hash=sha,
            file_metadata=meta,
        )
        db.add(row)
        await db.commit()
        return row


async def reread(sessions, source_id: int) -> QueueSource:
    async with sessions() as db:
        return await db.get(QueueSource, source_id)


async def test_publish_copies_metadata_from_library_row_of_same_hash(sessions, tmp_path):
    path = tmp_path / "lid.3mf"
    sha = make_3mf(path)
    await a_library_row(
        sessions, path, sha, {"plates": PLATES, EXTRACTION_KEY: {"version": EXTRACTION_VERSION, "hash": sha}}
    )

    source = await reread(sessions, (await publish(sessions, path)).id)

    assert source.plate_metadata == {"plates": PLATES}
    assert source.metadata_version == EXTRACTION_VERSION


async def test_publish_copies_metadata_from_previous_version_record(sessions, tmp_path):
    current = tmp_path / "current.3mf"
    make_3mf(current, b"<new/>")
    old = tmp_path / "old.3mf"
    old_sha = make_3mf(old, b"<old/>")
    row = await a_library_row(sessions, current, "c" * 64, {"plates": []})
    async with sessions() as db:
        db.add(
            LibraryFileVersion(
                library_file_id=row.id,
                file_hash=old_sha,
                file_size=old.stat().st_size,
                file_type="3mf",
                file_metadata={"plates": PLATES, EXTRACTION_KEY: {"version": EXTRACTION_VERSION, "hash": old_sha}},
                origin="upload",
            )
        )
        await db.commit()

    source = await reread(sessions, (await publish(sessions, old)).id)

    assert source.plate_metadata == {"plates": PLATES}


async def test_publish_leaves_metadata_null_without_a_match(sessions, tmp_path):
    path = tmp_path / "alone.3mf"
    make_3mf(path)

    source = await reread(sessions, (await publish(sessions, path)).id)

    assert source.plate_metadata is None
    assert source.metadata_version is None


async def test_publish_does_not_copy_a_reading_by_an_older_extractor(sessions, tmp_path):
    """G03 §H1 (C26): a library row read before the extractor learnt the 0 g support filament is not
    copied; the describer reads the source's own bytes."""
    path = tmp_path / "lid.3mf"
    sha = make_3mf(path)
    await a_library_row(
        sessions, path, sha, {"plates": PLATES, EXTRACTION_KEY: {"version": EXTRACTION_VERSION - 1, "hash": sha}}
    )

    source = await reread(sessions, (await publish(sessions, path)).id)

    assert source.plate_metadata is None


async def test_a_source_read_by_an_older_extractor_is_read_again(sessions, tmp_path):
    """G03 §H1 (C26): a source keeps its older description until the describer has read its bytes again."""
    path = tmp_path / "old.3mf"
    make_3mf(path)
    source = await publish(sessions, path)
    async with sessions() as db:
        row = await db.get(QueueSource, source.id)
        row.plate_metadata = {"plates": [{"index": 1}]}
        row.metadata_version = EXTRACTION_VERSION - 1
        await db.commit()
    newer = {"plates": PLATES, EXTRACTION_KEY: {"version": EXTRACTION_VERSION, "hash": "x"}}

    async def prepare(_path: Path) -> dict:
        assert (await reread(sessions, source.id)).plate_metadata == {"plates": [{"index": 1}]}
        return newer

    assert await queue_sources.backfill_metadata(session_factory=sessions, prepare=prepare) == 1
    described = await reread(sessions, source.id)
    assert described.plate_metadata == {"plates": PLATES}
    assert described.metadata_version == EXTRACTION_VERSION
    # Read once: a current reading is not taken again.
    assert await queue_sources.backfill_metadata(session_factory=sessions, prepare=prepare) == 0


async def test_a_reading_by_an_older_extractor_is_not_written_and_not_retried(sessions, tmp_path):
    path = tmp_path / "a.3mf"
    make_3mf(path)
    source = await publish(sessions, path)
    calls = []

    async def stale(_path: Path) -> dict:
        calls.append(1)
        return {"plates": PLATES, EXTRACTION_KEY: {"version": EXTRACTION_VERSION - 1, "hash": "x"}}

    assert await queue_sources.backfill_metadata(session_factory=sessions, prepare=stale) == 0
    assert await queue_sources.backfill_metadata(session_factory=sessions, prepare=stale) == 0
    assert calls == [1]
    assert (await reread(sessions, source.id)).plate_metadata is None


async def test_backfill_describes_pinned_source_and_skips_deleting(sessions, tmp_path):
    first = tmp_path / "a.3mf"
    make_3mf(first, b"<a/>")
    second = tmp_path / "b.3mf"
    make_3mf(second, b"<b/>")
    described = await publish(sessions, first)
    deleting = await publish(sessions, second)
    async with sessions() as db:
        (await db.get(QueueSource, deleting.id)).state = STATE_DELETING
        await db.commit()

    seen_pins: list[bool] = []

    async def prepare(path: Path) -> dict:
        seen_pins.append(described.id in queue_sources.pinned_source_ids())
        return {"plates": PLATES, EXTRACTION_KEY: {"version": EXTRACTION_VERSION, "hash": "x"}}

    count = await queue_sources.backfill_metadata(session_factory=sessions, prepare=prepare)

    assert count == 1
    assert seen_pins == [True]
    assert (await reread(sessions, described.id)).plate_metadata == {"plates": PLATES}
    assert (await reread(sessions, deleting.id)).plate_metadata is None


async def test_backfill_skips_source_whose_hash_changed_under_it(sessions, tmp_path):
    path = tmp_path / "a.3mf"
    make_3mf(path)
    source = await publish(sessions, path)

    async def prepare(_path: Path) -> dict:
        # The row is no longer the bytes that were read: a repair, a restore.
        async with sessions() as db:
            (await db.get(QueueSource, source.id)).state = STATE_DELETING
            await db.commit()
        return {"plates": PLATES}

    assert await queue_sources.backfill_metadata(session_factory=sessions, prepare=prepare) == 0
    assert (await reread(sessions, source.id)).plate_metadata is None


async def test_backfill_waits_for_the_library_file_service(sessions, tmp_path):
    """At start the describer can run before the library file service is up: that is a wait, not the
    source's failure — the source is not set aside, and the next pass describes it."""
    from backend.app.services.library_file_runtime import LibraryFileServiceUnavailable

    path = tmp_path / "a.3mf"
    make_3mf(path)
    source = await publish(sessions, path)

    async def not_yet(_path: Path) -> dict:
        raise LibraryFileServiceUnavailable("library file service unavailable")

    assert await queue_sources.backfill_metadata(session_factory=sessions, prepare=not_yet) == 0
    assert source.id not in queue_sources._describe_failed

    async def ready(_path: Path) -> dict:
        return {"plates": PLATES, EXTRACTION_KEY: {"version": EXTRACTION_VERSION, "hash": "x"}}

    assert await queue_sources.backfill_metadata(session_factory=sessions, prepare=ready) == 1
    assert (await reread(sessions, source.id)).plate_metadata == {"plates": PLATES}


async def test_a_worker_that_died_on_the_file_sets_only_that_source_aside(sessions, tmp_path):
    """A request the monitor interrupted with the broker serving is a plain RuntimeError: the file's own failure.
    The describer sets that source aside and goes on – it waits only for the service's typed refusal."""
    first, second = tmp_path / "a.3mf", tmp_path / "b.3mf"
    make_3mf(first)
    make_3mf(second, payload=b"<other/>")
    killer = await publish(sessions, first)
    other = await publish(sessions, second)
    read = []

    async def died_on_the_first(path: Path) -> dict:
        read.append(path)
        if len(read) == 1:
            raise RuntimeError("library file service unavailable")
        return {"plates": PLATES, EXTRACTION_KEY: {"version": EXTRACTION_VERSION, "hash": "x"}}

    try:
        assert await queue_sources.backfill_metadata(session_factory=sessions, prepare=died_on_the_first) == 1
        assert len(read) == 2
        assert {killer.id, other.id} & queue_sources._describe_failed == {killer.id}
    finally:
        queue_sources._describe_failed.discard(killer.id)


def test_the_library_file_service_getter_says_it_is_not_up():
    from backend.app.services import library_file_runtime

    saved = library_file_runtime.runtime
    library_file_runtime.runtime = None
    try:
        with pytest.raises(library_file_runtime.LibraryFileServiceUnavailable):
            library_file_runtime.get_library_file_runtime()
    finally:
        library_file_runtime.runtime = saved


def test_the_describer_is_woken_once_the_library_file_service_is_up():
    """The describer's first pass runs at start, before the library file service; the worker group's
    start of that service wakes it again right after the service is up (services/worker_group.py)."""
    source = (Path(__file__).resolve().parents[2] / "app" / "services" / "worker_group.py").read_text(encoding="utf-8")
    start = source.index("await library_file_runtime.start_library_file_runtime(")
    wake = source.find("queue_sources.wake_describer()", start)
    assert wake != -1 and wake - start < 600, "wake_describer() must follow start_library_file_runtime()"


async def test_only_queue_sources_writes_the_metadata():
    """The column has one writer (inv-queue-job-owns-its-bytes)."""
    root = Path(__file__).resolve().parents[2] / "app"
    assignment = re.compile(r"\bplate_metadata\s*=(?!=)")
    writers = sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if assignment.search(p.read_text(encoding="utf-8"))
        and p.name not in {"queue_source.py", "m281_library_file_versions.py"}
    )
    assert writers == ["services/queue_sources.py"]
