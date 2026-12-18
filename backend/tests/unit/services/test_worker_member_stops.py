"""Every member stop of the worker group answers whether its processes are proven gone, and an unproven stop
keeps its module singleton: a reader then sees the real state, never «nothing is there» (worker group spec §1)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.services import (
    analysis_runtime,
    library_file_runtime,
    local_worker_broker,
    part_render_runtime as prr,
    part_render_scheduler as prs,
)
from backend.app.services.assembly import runtime as assembly_runtime


class _Worker:
    """A member runtime whose stop sets the flags it is told to."""

    def __init__(self, *, uncertain=False, slot_held=False, active=False, raises=None):
        self.uncertain = False
        self._after = uncertain
        self.slot = asyncio.Lock()
        self._slot_held = slot_held
        self.active = {object()} if active else set()
        self._raises = raises
        self.stopped = 0

    async def stop(self):
        self.stopped += 1
        self.uncertain = self._after
        if self._slot_held:
            await self.slot.acquire()
        if self._raises:
            raise self._raises

    def quiesced(self):
        return not self.active and not self.uncertain


@pytest.mark.parametrize(
    "worker, proven",
    [
        ({}, True),
        ({"uncertain": True}, False),
        ({"slot_held": True}, False),
        ({"raises": RuntimeError("boom")}, False),
    ],
)
async def test_analysis_stop_answers_and_keeps_an_unproven_runtime(monkeypatch, worker, proven):
    fake = _Worker(**worker)
    monkeypatch.setattr(analysis_runtime, "runtime", fake)
    assert await analysis_runtime.stop_analysis_runtime() is proven
    assert analysis_runtime.runtime is (None if proven else fake)


async def test_analysis_stop_without_a_runtime_is_proven(monkeypatch):
    monkeypatch.setattr(analysis_runtime, "runtime", None)
    assert await analysis_runtime.stop_analysis_runtime() is True


@pytest.mark.parametrize(
    "worker, proven",
    [({}, True), ({"uncertain": True}, False), ({"active": True}, False), ({"raises": OSError()}, False)],
)
async def test_assembly_stop_answers_and_keeps_an_unproven_runtime(monkeypatch, worker, proven):
    fake = _Worker(**worker)
    monkeypatch.setattr(assembly_runtime, "runtime", fake)
    assert await assembly_runtime.stop_assembly_runtime() is proven
    assert assembly_runtime.runtime is (None if proven else fake)
    if "raises" not in worker:
        assert assembly_runtime.assembly_quiesced() is proven  # the restore reads the kept runtime


@pytest.mark.parametrize(
    "worker, proven", [({}, True), ({"uncertain": True}, False), ({"raises": RuntimeError()}, False)]
)
async def test_library_file_stop_answers_and_never_touches_upload_writes(monkeypatch, worker, proven):
    fake = _Worker(**worker)
    owner = library_file_runtime.UploadWriteOwner()
    monkeypatch.setattr(library_file_runtime, "upload_writes", owner)
    monkeypatch.setattr(library_file_runtime, "runtime", fake)
    assert await library_file_runtime.stop_library_file_runtime() is proven
    assert library_file_runtime.runtime is (None if proven else fake)
    assert owner.closed is False


async def test_library_file_quiesce_at_shutdown_logs_a_running_write(monkeypatch, caplog):
    owner = library_file_runtime.UploadWriteOwner()
    monkeypatch.setattr(library_file_runtime, "upload_writes", owner)
    await owner.run(lambda: None)
    assert await library_file_runtime.quiesce_upload_writes_at_shutdown(0.01) is True
    assert owner.closed
    owner.closed = False
    hold = asyncio.get_running_loop().create_future()
    owner.tasks.add(hold)
    with caplog.at_level("WARNING", logger=library_file_runtime.__name__):
        assert await library_file_runtime.quiesce_upload_writes_at_shutdown(0.01) is False
    assert "Library upload writes were still running at shutdown" in caplog.text
    hold.cancel()


async def test_stop_broker_answers_proven(monkeypatch):
    owner = SimpleNamespace(stop=AsyncMock())
    monkeypatch.setattr(local_worker_broker, "_owner", owner)
    assert await local_worker_broker.stop_local_worker_broker() is True
    assert local_worker_broker.get_local_worker_broker() is None


async def test_stop_broker_answers_unproven_when_its_stop_raises(monkeypatch):
    owner = SimpleNamespace(stop=AsyncMock(side_effect=RuntimeError("store lock")))
    monkeypatch.setattr(local_worker_broker, "_owner", owner)
    assert await local_worker_broker.stop_local_worker_broker() is False


async def test_stop_broker_without_a_broker_is_proven(monkeypatch):
    monkeypatch.setattr(local_worker_broker, "_owner", None)
    assert await local_worker_broker.stop_local_worker_broker() is True


@pytest.mark.parametrize("proven", [True, False])
async def test_a_scheduler_is_cleared_only_by_a_proven_stop(monkeypatch, proven):
    scheduler = SimpleNamespace(stop=AsyncMock(return_value=proven))
    monkeypatch.setattr(prs, "scheduler", scheduler)
    assert await prs.stop_part_render_scheduler("broker_lost") is proven
    assert prs.scheduler is (None if proven else scheduler)


@pytest.mark.parametrize("provision", [True, False])
async def test_start_part_render_provisions_only_when_asked(monkeypatch, tmp_path, provision):
    runtime = SimpleNamespace(provisioned=False)
    runtime.start_provisioning = lambda: setattr(runtime, "provisioned", True)

    async def started(base, app_dir):
        return runtime

    class Scheduler:
        def __init__(self, *args):
            pass

        def start_in_background(self):
            pass

    monkeypatch.setattr(prs, "start_part_render_runtime", started)
    monkeypatch.setattr(prs, "PartRenderScheduler", Scheduler)
    monkeypatch.setattr(prs, "scheduler", None)
    await prs.start_part_render(tmp_path, tmp_path, provision=provision)
    assert runtime.provisioned is provision


def test_stop_part_render_is_gone():
    """The lifespan stops part renders through the worker group; no second shutdown door stays behind."""
    assert not hasattr(prs, "stop_part_render")


@pytest.mark.parametrize(
    "provisioning, unfinished",
    [("none", False), ("running", True), ("cancelled", True), ("done", False)],
)
async def test_provisioning_unfinished_is_read_from_the_current_runtime(monkeypatch, provisioning, unfinished):
    task = None
    if provisioning != "none":
        task = asyncio.create_task(asyncio.sleep(0 if provisioning == "done" else 10))
        if provisioning == "cancelled":
            task.cancel()
        if provisioning != "running":
            await asyncio.gather(task, return_exceptions=True)
    monkeypatch.setattr(prr, "runtime", SimpleNamespace(provisioning=task))
    try:
        assert prr.part_render_provisioning_unfinished() is unfinished
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def test_provisioning_unfinished_without_a_runtime_is_false(monkeypatch):
    monkeypatch.setattr(prr, "runtime", None)
    assert prr.part_render_provisioning_unfinished() is False
