"""A STEP attempt hands its converter's mesh out as ``view_mesh`` — bound to that converter's own numbers, and never
at the cost of the picture (spec §4.2–4.5)."""

from __future__ import annotations

import asyncio
import hashlib
import struct
import time

import pytest

from backend.app.services.preview_protocol import VERSION, VIEW_MESH_RESERVE_SECONDS, Command

ATTEMPT = "a" * 32


def _stl(triangles: int, salt: int = 0) -> bytes:
    header = b"BamDude STEP preview".ljust(80, b"\0") + struct.pack("<I", triangles)
    body = b"".join(struct.pack("<12fH", 0, 0, 1, salt, 0, 0, 1, 0, 0, 0, 1, i, 0) for i in range(triangles))
    return header + body


def _command(seconds: float = 90) -> Command:
    return Command.parse(
        {
            "protocol_version": VERSION,
            "app_generation": "g",
            "service_epoch": "e",
            "attempt_id": ATTEMPT,
            "attempt_seq": 1,
            "operation": "run",
            "deadline_monotonic_ns": time.monotonic_ns() + int(seconds * 1e9),
            "manifest": [{"role": "mesh", "key": f"{ATTEMPT}_mesh", "kind": "step", "size": 1, "digest": "b" * 64}],
            "cad": {"manifest_digest": "c" * 64, "bundle_key": "win-x64-cp312"},
            "redraw": [],
        },
        "g",
        "e",
    )


def _converted(data: bytes, triangles: int) -> dict:
    return {"triangles": triangles, "stl_bytes": len(data), "stl_sha256": hashlib.sha256(data).hexdigest()}


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """The service's run() with its transfer faked: ``put`` records every artifact (or raises what ``fail`` names
    for a role); ``step`` writes the converter's mesh.stl and the picture, and returns the converter's numbers."""
    import backend.app.preview_service as module

    staging = tmp_path / "staging"
    staging.mkdir()
    service = module.Service(
        {"cache": str(tmp_path / "cache"), "staging": str(staging), "url": "nats://unused", "token": "t", "bucket": "b"}
    )
    state = {"put": [], "fail": {}, "mesh": _stl(12), "converted": None}

    class _Transfer:
        def jetstream(self, **kwargs):
            return self

        async def object_store(self, bucket):
            return object()

    async def connect(*args, **kwargs):
        return _Transfer()

    async def closed(nc, **kwargs):
        return True

    async def put(store, path, ref, deadline, **kwargs):
        failure = state["fail"].get(ref.role)
        if failure is not None:
            raise failure
        state["put"].append((ref, path.read_bytes(), deadline))

    async def step(root, command, store, progress):
        (root / "mesh.stl").write_bytes(state["mesh"])
        (root / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
        return state["converted"] or _converted(state["mesh"], 12)

    monkeypatch.setattr(module.nats, "connect", connect)
    monkeypatch.setattr(module, "close_transfer", closed)
    monkeypatch.setattr(module, "put", put)
    monkeypatch.setattr(service, "step", step)
    return module, service, state


def _roles(state) -> list[str]:
    return [ref.role for ref, _, _ in state["put"]]


@pytest.mark.asyncio
async def test_step_publishes_view_mesh_bound_to_the_converter(harness):
    module, service, state = harness
    reply = await service.run(_command())
    assert reply["outcome"] == "ok"
    assert [item["role"] for item in reply["manifest"]] == ["preview", "view_mesh"]
    sha = hashlib.sha256(state["mesh"]).hexdigest()
    assert reply["view_mesh"] == {"triangles": 12, "stl_sha256": sha}
    ref, data, _ = state["put"][1]
    assert (ref.role, ref.kind, ref.digest, ref.size, data) == (
        "view_mesh",
        "stl",
        sha,
        len(state["mesh"]),
        state["mesh"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("bytes", "stl_bytes"),
        ("count", "stl_count"),
        ("sha", "stl_sha256"),
    ],
)
async def test_view_mesh_mismatch_is_dropped_and_named(harness, change, why):
    module, service, state = harness
    data = _stl(12)
    converted = _converted(data, 12)
    if change == "bytes":
        state["mesh"] = data + b"\0" * 50  # one more record than the converter wrote
    elif change == "count":
        state["mesh"] = data[:80] + struct.pack("<I", 11) + data[84:]
        converted["stl_sha256"] = hashlib.sha256(state["mesh"]).hexdigest()
    else:
        state["mesh"] = _stl(12, salt=1)  # same size and count, other bytes
    state["converted"] = converted
    reply = await service.run(_command())
    assert reply["outcome"] == "ok" and "view_mesh" not in reply
    assert _roles(state) == ["preview"]
    # the service's own log is a bounded child buffer: the reason travels in the reply, main logs it
    assert reply["view_mesh_dropped"] == why


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "why"),
    [
        (OSError(r"C:\Users\someone\store went away"), "OSError"),
        (TimeoutError(), "TimeoutError"),
    ],
)
async def test_view_mesh_upload_failure_keeps_the_picture(harness, failure, why):
    module, service, state = harness
    state["fail"]["view_mesh"] = failure
    reply = await service.run(_command())
    assert reply["outcome"] == "ok" and "view_mesh" not in reply
    assert [item["role"] for item in reply["manifest"]] == ["preview"]
    assert reply["view_mesh_dropped"] == why  # a class name, never the exception's text


@pytest.mark.asyncio
async def test_view_mesh_upload_is_bounded_by_the_reserve(harness):
    module, service, state = harness
    command = _command()
    await service.run(command)
    _, _, deadline = state["put"][1]
    assert deadline == command.deadline_monotonic_ns - int(VIEW_MESH_RESERVE_SECONDS * 1e9)


@pytest.mark.asyncio
async def test_view_mesh_skipped_inside_the_reserve(harness):
    module, service, state = harness
    reply = await service.run(_command(seconds=VIEW_MESH_RESERVE_SECONDS / 2))
    assert reply["outcome"] == "ok" and "view_mesh" not in reply
    assert _roles(state) == ["preview"]
    assert reply["view_mesh_dropped"] == "deadline_reserve"


@pytest.mark.asyncio
async def test_cancel_during_view_mesh_upload_is_canceled(harness):
    module, service, state = harness
    state["fail"]["view_mesh"] = asyncio.CancelledError()
    reply = await service.run(_command())
    assert reply["outcome"] == "canceled"


@pytest.mark.asyncio
async def test_view_mesh_upload_over_attempt_bytes_is_dropped(harness, monkeypatch):
    module, service, state = harness
    # room for the STEP input and the picture, not for the mesh
    monkeypatch.setattr(module, "ATTEMPT_BYTES", 1 + 72 + len(state["mesh"]) - 1)
    reply = await service.run(_command())
    assert reply["outcome"] == "ok" and "view_mesh" not in reply
    assert _roles(state) == ["preview"]
    assert reply["view_mesh_dropped"] == "resource_limit"


@pytest.mark.asyncio
async def test_a_mesh_attempt_never_offers_a_view_mesh(harness, tmp_path, monkeypatch):
    """STL/OBJ thumbnails keep their one output: the view mesh is a STEP attempt's only."""
    module, service, state = harness
    attempt = "d" * 32
    command = Command.parse(
        {
            "protocol_version": VERSION,
            "app_generation": "g",
            "service_epoch": "e",
            "attempt_id": attempt,
            "attempt_seq": 1,
            "operation": "run",
            "deadline_monotonic_ns": time.monotonic_ns() + int(90e9),
            "manifest": [{"role": "mesh", "key": f"{attempt}_mesh", "kind": "stl", "size": 1, "digest": "b" * 64}],
            "cad": None,
            "redraw": [],
        },
        "g",
        "e",
    )

    async def get(store, ref, path, deadline, **kwargs):
        path.write_bytes(_stl(12))

    async def render(root, operation, deadline, kind="stl", **kwargs):
        (root / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
        return {"outcome": "ok"}

    monkeypatch.setattr(module, "get", get)
    monkeypatch.setattr(service, "render", render)
    reply = await service.run(command)
    assert reply["outcome"] == "ok" and "view_mesh" not in reply
    assert _roles(state) == ["preview"]
