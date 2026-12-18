"""Worker group spec §2: the group restarts part render in the same process. A start after a proven stop finds its
earlier generation's staging gone and starts clean; a start that finds it kept -- the owner is this very process,
still alive -- cannot prove that run over and stays ownership_uncertain."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.services import part_render_runtime as prr, worker_group
from backend.app.services.local_worker_broker import LocalWorkerBroker

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
async def broker(tmp_path, monkeypatch):
    started = LocalWorkerBroker(tmp_path / ".cache" / "preview-service")
    await started.start()
    monkeypatch.setattr(prr, "get_local_worker_broker", lambda: started)
    monkeypatch.setattr(prr, "runtime", None)
    try:
        yield started
    finally:
        await prr.stop_part_render_runtime()
        await started.stop()


async def test_second_start_after_proven_stop_is_not_uncertain(tmp_path, broker):
    first = await prr.start_part_render_runtime(tmp_path, ROOT)
    assert not first.uncertain, first.reason
    assert await worker_group.group.stop_member("part_render", "test") is True
    second = await prr.start_part_render_runtime(tmp_path, ROOT)
    assert second is not first
    assert not second.uncertain
    assert second.reason != "ownership_uncertain"


async def test_second_start_after_retained_staging_is_uncertain(tmp_path, broker, monkeypatch):
    first = await prr.start_part_render_runtime(tmp_path, ROOT)
    assert not first.uncertain, first.reason
    real_cleanup = prr.cleanup_owned
    monkeypatch.setattr(
        prr, "cleanup_owned", lambda path: SimpleNamespace(status="retained_error", error_type="PermissionError")
    )
    await worker_group.group.stop_member("part_render", "test")
    assert first.staging.is_dir()  # the generation's staging is kept, its owner record with it
    monkeypatch.setattr(prr, "cleanup_owned", real_cleanup)
    second = await prr.start_part_render_runtime(tmp_path, ROOT)
    assert second.uncertain
    assert second.reason == "ownership_uncertain"
