"""Untrusted local messages must be rejected before opening any artifact."""

import uuid

import pytest

from backend.app.services.preview_protocol import (
    CAD_TRIANGLES,
    OUTCOMES,
    STAGES,
    VERSION,
    Artifact,
    Command,
    PreviewError,
    attempt_kind,
    decode,
    encode,
    view_mesh_claim,
)

CAD = {"manifest_digest": "d" * 64, "bundle_key": "win-x64-cp312"}


def command():
    return {
        "protocol_version": VERSION,
        "app_generation": "a",
        "service_epoch": "b",
        "attempt_id": uuid.uuid4().hex,
        "attempt_seq": 1,
        "operation": "run",
        "deadline_monotonic_ns": 123,
        "manifest": [],
        "cad": None,
        "redraw": [],
    }


def mesh(value, kind, role="mesh"):
    return {"role": role, "key": f"{value['attempt_id']}_{role}", "kind": kind, "size": 10, "digest": "a" * 64}


def test_roundtrip():
    value = command()
    assert Command.parse(decode(encode(value)), "a", "b").wire() == value


@pytest.mark.parametrize(
    "change",
    [
        {"protocol_version": VERSION + 1},
        {"protocol_version": VERSION - 1},  # an old service or main never talks to a new one
        {"protocol_version": True},
        {"service_epoch": "old"},
        {"app_generation": "old"},
        {"attempt_id": "../secret"},
        {"attempt_seq": True},
        {"attempt_seq": 0},
        {"operation": "exec"},
        {"path": "secret"},
        {"manifest": {}},
    ],
)
def test_closed_envelope(change):
    with pytest.raises(PreviewError):
        Command.parse({**command(), **change}, "a", "b")


def test_a_sliced_attempt_names_its_plates_to_redraw():
    value = command()
    value["manifest"] = [mesh(value, "3mf", role="sliced")]
    value["redraw"] = [1, 7]
    parsed = Command.parse(decode(encode(value)), "a", "b")
    assert parsed.redraw == (1, 7)
    assert parsed.wire() == value


@pytest.mark.parametrize(
    "redraw", [None, {}, [0], [-1], [True], ["1"], [1.0], [2, 1], [1, 1], [513], [1] * 600], ids=lambda v: repr(v)[:12]
)
def test_the_plates_to_redraw_are_closed(redraw):
    value = command()
    value["manifest"] = [mesh(value, "3mf", role="sliced")]
    with pytest.raises(PreviewError):
        Command.parse({**value, "redraw": redraw}, "a", "b")


def test_only_a_sliced_attempt_redraws_plates():
    value = command()
    value["manifest"] = [mesh(value, "stl")]
    with pytest.raises(PreviewError):
        Command.parse({**value, "redraw": [1]}, "a", "b")


def test_artifact_cannot_address_another_attempt():
    value = command()
    value["manifest"] = [{"role": "mesh", "key": "other_mesh", "kind": "stl", "size": 10, "digest": "a" * 64}]
    with pytest.raises(PreviewError):
        Command.parse(value, "a", "b")


@pytest.mark.parametrize("payload", [b"[]", b"null", b"{", b" " * 16385], ids=["array", "null", "invalid", "oversized"])
def test_invalid_json(payload):
    with pytest.raises(PreviewError):
        decode(payload)


@pytest.mark.asyncio
async def test_service_failed_cleanup_cannot_leave_permanent_busy():
    import time
    from unittest.mock import AsyncMock

    from backend.app.preview_service import Service

    service = Service({})
    value = command()
    value["deadline_monotonic_ns"] = time.monotonic_ns() + 5_000_000_000
    value["operation"] = "run"
    value["manifest"] = [
        {"role": "mesh", "key": f"{value['attempt_id']}_mesh", "kind": "stl", "size": 1, "digest": "a" * 64}
    ]
    service.run = AsyncMock(side_effect=OSError("cleanup I/O failure"))
    assert await service.command(Command.parse(value, "a", "b")) == {"outcome": "unavailable"}
    assert service.active is None and service.task is None
    value["attempt_seq"] += 1
    service.run = AsyncMock(return_value={"outcome": "ok"})
    assert await service.command(Command.parse(value, "a", "b")) == {"outcome": "ok"}


def test_version_four_is_the_contract():
    assert VERSION == 4  # 3 = a STEP attempt's view_mesh output, 4 = a sliced attempt's plates to redraw
    assert "cad_unavailable" in OUTCOMES
    assert STAGES == ("snapshot", "cad_import", "transfer", "mesh", "mesh_write", "png", "publish")


@pytest.mark.parametrize("kind", ["step", "stp"])
def test_a_step_mesh_carries_exactly_one_cad_descriptor(kind):
    value = command()
    value["manifest"] = [mesh(value, kind)]
    value["cad"] = dict(CAD)
    parsed = Command.parse(value, "a", "b")
    assert parsed.cad == CAD and attempt_kind(parsed.manifest) == "step"
    assert Command.parse(decode(encode(parsed.wire())), "a", "b") == parsed


@pytest.mark.parametrize(
    ("kind", "cad"),
    [
        ("step", None),  # STEP without the bundle it may use
        ("stl", CAD),  # a descriptor on a non-CAD attempt
        ("step", {**CAD, "path": "C:/x"}),  # closed: no absolute path from anywhere
        ("step", {"manifest_digest": "d" * 63, "bundle_key": "win-x64-cp312"}),
        ("step", {"manifest_digest": "d" * 64, "bundle_key": "../../etc"}),
        ("step", {"manifest_digest": "d" * 64, "bundle_key": "win-x64-cp312/.."}),
    ],
)
def test_cad_descriptor_is_closed(kind, cad):
    value = command()
    value["manifest"] = [mesh(value, kind)]
    value["cad"] = cad
    with pytest.raises(PreviewError):
        Command.parse(value, "a", "b")


def test_step_and_sliced_never_share_an_attempt():
    value = command()
    value["manifest"] = [mesh(value, "3mf", role="sliced"), mesh(value, "step")]
    value["cad"] = dict(CAD)
    with pytest.raises(PreviewError):
        Command.parse(value, "a", "b")


def test_kind_comes_from_the_role_not_the_first_manifest_entry():
    value = command()
    value["manifest"] = [mesh(value, "png", role="source_png"), mesh(value, "3mf", role="sliced")]
    assert attempt_kind(Command.parse(value, "a", "b").manifest) == "sliced"
    value = command()
    value["manifest"] = [mesh(value, "stl")]
    assert attempt_kind(Command.parse(value, "a", "b").manifest) == "mesh"


def test_no_hardcoded_protocol_version_literal_in_the_preview_pair():
    import ast
    from pathlib import Path

    app = Path(__file__).resolve().parents[3] / "app"
    for rel in ("services/preview_runtime.py", "preview_service.py"):
        tree = ast.parse((app / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Command":
                first = node.args[0] if node.args else None
                assert not isinstance(first, ast.Constant), (rel, node.lineno)
            if isinstance(node, ast.Dict):
                for key, val in zip(node.keys, node.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value == "protocol_version":
                        assert not isinstance(val, ast.Constant), (rel, node.lineno)
            if isinstance(node, ast.Compare) and any(
                isinstance(c, ast.Constant) and c.value == 1 for c in node.comparators
            ):
                text = ast.unparse(node)
                assert "protocol_version" not in text, (rel, node.lineno, text)


def test_view_mesh_is_an_stl_output_role():
    attempt = uuid.uuid4().hex
    item = {"role": "view_mesh", "key": f"{attempt}_view_mesh", "kind": "stl", "size": 84, "digest": "a" * 64}
    assert Artifact.parse(item, attempt).role == "view_mesh"
    with pytest.raises(PreviewError):
        Artifact.parse({**item, "kind": "png"}, attempt)


def test_view_mesh_never_enters_an_input_manifest():
    value = command()
    value["manifest"] = [mesh(value, "step"), mesh(value, "stl", role="view_mesh")]
    value["cad"] = dict(CAD)
    with pytest.raises(PreviewError):
        Command.parse(value, "a", "b")
    value = command()
    value["manifest"] = [mesh(value, "stl", role="view_mesh")]
    with pytest.raises(PreviewError):
        Command.parse(value, "a", "b")


@pytest.mark.parametrize(
    "claim",
    [
        {"triangles": 12, "stl_sha256": "a" * 64, "extra": 1},
        {"triangles": 0, "stl_sha256": "a" * 64},
        {"triangles": CAD_TRIANGLES + 1, "stl_sha256": "a" * 64},
        {"triangles": True, "stl_sha256": "a" * 64},
        {"triangles": 12, "stl_sha256": "A" * 64},
        {"triangles": 12},
        None,
        [12, "a" * 64],
    ],
)
def test_view_mesh_claim_is_closed(claim):
    assert view_mesh_claim({"triangles": 12, "stl_sha256": "a" * 64}) == (12, "a" * 64)
    assert view_mesh_claim({"triangles": CAD_TRIANGLES, "stl_sha256": "b" * 64}) == (CAD_TRIANGLES, "b" * 64)
    assert view_mesh_claim(claim) is None
