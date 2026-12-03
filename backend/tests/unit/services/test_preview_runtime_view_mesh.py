"""Main takes a STEP attempt's ``view_mesh`` as an OPTIONAL output (spec §4.4–4.5): bound to the service's claim
and the artifact's digest, downloaded inside the attempt's reserve, and never at the cost of the picture.

A real broker and service; the run's reply is played by the test (``_run_or_revoke``), which puts the artifacts it
names into the attempt's bucket as the service would."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import struct
import time

import pytest

from backend.app.services import preview_runtime as module
from backend.app.services.preview_artifacts import describe, put
from backend.app.services.preview_protocol import VIEW_MESH_RESERVE_SECONDS, PreviewError, decode, encode
from backend.app.services.preview_runtime import PreviewRuntime

STEP = (b"ISO-10303-21;\nEND-ISO-10303-21;\n", "step")
LOGGER = "backend.app.services.preview_runtime"


def _stl(triangles: int = 12) -> bytes:
    header = b"BamDude STEP preview".ljust(80, b"\0") + struct.pack("<I", triangles)
    return header + b"".join(struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, i, 0) for i in range(triangles))


def _png() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 10, 10)).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
async def runtime(tmp_path, monkeypatch):
    from backend.tests.preview_support import started

    rt = PreviewRuntime(tmp_path / "preview")
    await started(rt)

    async def cad():
        return {"manifest_digest": "c" * 64, "bundle_key": "win-x64-cp312"}

    monkeypatch.setattr(rt, "cad_descriptor", cad)
    try:
        yield rt
    finally:
        await rt.stop()


async def _offer(rt, tmp_path, command, role: str, kind: str, data: bytes) -> dict:
    """Put one artifact into the attempt's bucket under its own key, as the service does; its manifest item."""
    path = tmp_path / f"offer-{command.attempt_id}-{role}.{kind}"
    path.write_bytes(data)
    deadline = time.monotonic_ns() + int(30e9)
    ref = describe(path, command.attempt_id, role, kind, deadline)
    await put(rt.store, path, ref, deadline)
    return ref.wire()


def _play(rt, monkeypatch, tmp_path, *, mesh: bytes | None = None, claim="auto", extra=None, before=None):
    """The service's run: a picture, the mesh when given, and the claim (``auto`` = the mesh's own numbers)."""
    seen = {}

    async def run(command, ticket, timeout):
        seen["command"], seen["ticket"] = command, ticket
        if before is not None:
            await before(command)
        manifest = [await _offer(rt, tmp_path, command, "preview", "png", _png())]
        reply = {"outcome": "ok", "manifest": manifest, **(extra or {})}
        if mesh is not None:
            manifest.append(await _offer(rt, tmp_path, command, "view_mesh", "stl", mesh))
            if claim == "auto":
                reply["view_mesh"] = {
                    "triangles": (len(mesh) - 84) // 50,
                    "stl_sha256": hashlib.sha256(mesh).hexdigest(),
                }
            elif claim is not None:
                reply["view_mesh"] = claim
        return reply

    monkeypatch.setattr(rt, "_run_or_revoke", run)
    return seen


def _watch_get(monkeypatch, on_view_mesh=None):
    """Record each download's (role, deadline); ``on_view_mesh`` runs before the mesh's real download."""
    calls = []
    real = module.get

    async def get(store, ref, path, deadline, **kwargs):
        calls.append((ref.role, deadline))
        if ref.role == "view_mesh" and on_view_mesh is not None:
            await on_view_mesh()
        return await real(store, ref, path, deadline, **kwargs)

    monkeypatch.setattr(module, "get", get)
    return calls


@pytest.mark.asyncio
async def test_final_reply_view_mesh_is_received_for_step(runtime, monkeypatch, tmp_path):
    mesh = _stl(12)
    _play(runtime, monkeypatch, tmp_path, mesh=mesh)
    async with runtime.attempt({"mesh": STEP}) as result:
        assert result.outcome == "ok"
        assert set(result.files) == {"preview", "view_mesh"}
        assert result.files["view_mesh"].read_bytes() == mesh
        assert result.view_mesh == (12, hashlib.sha256(mesh).hexdigest())


@pytest.mark.asyncio
async def test_view_mesh_download_is_bounded_by_the_reserve(runtime, monkeypatch, tmp_path):
    calls = _watch_get(monkeypatch)
    _play(runtime, monkeypatch, tmp_path, mesh=_stl(12))
    deadline = time.monotonic_ns() + int(60e9)
    async with runtime.attempt({"mesh": STEP}, deadline=deadline) as result:
        assert result.outcome == "ok"
    assert dict(calls)["view_mesh"] == deadline - int(VIEW_MESH_RESERVE_SECONDS * 1e9)
    assert dict(calls)["preview"] == deadline


@pytest.mark.asyncio
async def test_view_mesh_skipped_inside_the_reserve(runtime, monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    calls = _watch_get(monkeypatch)
    _play(runtime, monkeypatch, tmp_path, mesh=_stl(12))
    deadline = time.monotonic_ns() + int(VIEW_MESH_RESERVE_SECONDS * 1e9 * 0.75)
    async with runtime.attempt({"mesh": STEP}, deadline=deadline) as result:
        assert result.outcome == "ok" and set(result.files) == {"preview"} and result.view_mesh is None
    assert [role for role, _ in calls] == ["preview"]
    assert "view_mesh_dropped why=deadline_reserve" in caplog.text


@pytest.mark.asyncio
async def test_checkpoint_naming_view_mesh_is_protocol_error(runtime, monkeypatch, tmp_path):
    answers = []

    async def checkpoint(command):
        item = await _offer(runtime, tmp_path, command, "view_mesh", "stl", _stl(12))
        payload = {"command": command.wire("checkpoint-receipt"), "manifest": [item]}
        message = await runtime.nc.request(command.subject + ".checkpoint", encode(payload), timeout=10)
        answers.append(decode(message.data))

    _play(runtime, monkeypatch, tmp_path, before=checkpoint)
    async with runtime.attempt({"mesh": STEP}) as result:
        assert result.outcome == "ok" and set(result.files) == {"preview"}
    assert answers == [{"outcome": "canceled"}]


@pytest.mark.asyncio
async def test_view_mesh_on_a_non_step_attempt_is_protocol_error(runtime, monkeypatch, tmp_path):
    _play(runtime, monkeypatch, tmp_path, mesh=_stl(12))
    async with runtime.attempt({"mesh": (_stl(4), "stl")}) as result:
        assert result.outcome == "protocol_error" and not result.files and result.view_mesh is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [PreviewError("resource_limit"), OSError("C:/Users/someone/disk went away")])
async def test_view_mesh_download_failure_keeps_the_picture(runtime, monkeypatch, tmp_path, caplog, failure):
    caplog.set_level(logging.WARNING, logger=LOGGER)

    async def fail():
        raise failure

    _watch_get(monkeypatch, fail)
    _play(runtime, monkeypatch, tmp_path, mesh=_stl(12))
    async with runtime.attempt({"mesh": STEP}) as result:
        assert result.outcome == "ok"
        assert set(result.files) == {"preview"} and result.view_mesh is None
    assert "view_mesh_dropped why=download" in caplog.text
    assert "someone" not in caplog.text  # the exception's class, never its text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claim",
    [
        None,  # the service named no claim
        {"triangles": 0, "stl_sha256": "a" * 64},  # not a claim at all
        {"triangles": 12, "stl_sha256": "a" * 64},  # another file's hash
        {"triangles": 11, "stl_sha256": hashlib.sha256(_stl(12)).hexdigest()},  # size is not 84 + 50·N
    ],
)
async def test_view_mesh_claim_mismatch_is_dropped(runtime, monkeypatch, tmp_path, caplog, claim):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    calls = _watch_get(monkeypatch)
    _play(runtime, monkeypatch, tmp_path, mesh=_stl(12), claim=claim)
    async with runtime.attempt({"mesh": STEP}) as result:
        assert result.outcome == "ok"
        assert set(result.files) == {"preview"} and result.view_mesh is None
    assert [role for role, _ in calls] == ["preview"]  # never downloaded
    assert "view_mesh_dropped why=claim" in caplog.text


@pytest.mark.asyncio
async def test_view_mesh_over_attempt_bytes_is_dropped(runtime, monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger=LOGGER)
    mesh = _stl(12)
    # room for the STEP input and the picture, not for the mesh
    monkeypatch.setattr(module, "ATTEMPT_BYTES", len(STEP[0]) + len(_png()) + len(mesh) - 1)
    _play(runtime, monkeypatch, tmp_path, mesh=mesh)
    async with runtime.attempt({"mesh": STEP}) as result:
        assert result.outcome == "ok" and set(result.files) == {"preview"} and result.view_mesh is None
    assert "view_mesh_dropped why=resource_limit" in caplog.text


@pytest.mark.asyncio
async def test_revoke_during_view_mesh_download_is_preempted(runtime, monkeypatch, tmp_path):
    holder = {}

    async def revoke():
        holder["seen"]["ticket"].revoke.set()  # a sliced attempt asks for the slot mid-download

    _watch_get(monkeypatch, revoke)
    holder["seen"] = _play(runtime, monkeypatch, tmp_path, mesh=_stl(12))
    async with runtime.attempt({"mesh": STEP}) as result:
        assert result.outcome == "preempted"
        assert not result.files and result.view_mesh is None


@pytest.mark.asyncio
async def test_cancel_during_view_mesh_download_is_canceled(runtime, monkeypatch, tmp_path):
    entered = asyncio.Event()

    async def held():
        entered.set()
        await asyncio.Event().wait()

    _watch_get(monkeypatch, held)
    _play(runtime, monkeypatch, tmp_path, mesh=_stl(12))

    async def caller():
        async with runtime.attempt({"mesh": STEP}) as result:
            return result.outcome

    task = asyncio.create_task(caller())
    await asyncio.wait_for(entered.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 20)


@pytest.mark.asyncio
async def test_service_dropped_view_mesh_is_logged_by_main(runtime, monkeypatch, tmp_path, caplog):
    """The service's log is a bounded child buffer: its reason travels in the reply and main logs it."""
    caplog.set_level(logging.WARNING, logger=LOGGER)
    _play(runtime, monkeypatch, tmp_path, extra={"view_mesh_dropped": "stl_sha256"})
    async with runtime.attempt({"mesh": STEP}) as result:
        assert result.outcome == "ok" and set(result.files) == {"preview"}
    assert "view_mesh_dropped why=stl_sha256 by=service" in caplog.text


@pytest.mark.asyncio
async def test_cleanup_deletes_the_view_mesh_object(runtime, monkeypatch, tmp_path):
    seen = _play(runtime, monkeypatch, tmp_path, mesh=_stl(12))
    async with runtime.attempt({"mesh": STEP}) as result:
        assert "view_mesh" in result.files
        key = f"{seen['command'].attempt_id}_view_mesh"
        assert (await runtime.store.get_info(key)).size == len(_stl(12))
    with pytest.raises(Exception):  # noqa: B017 — nats-py's ObjectNotFoundError, whatever its import path
        await runtime.store.get_info(key)
