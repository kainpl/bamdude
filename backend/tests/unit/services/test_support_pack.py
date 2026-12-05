"""The support pack: one builder on disk, for the manual download and the relay upload alike.

The support info itself has its own tests (``test_support_bundle_fields`` and
friends); here ``_build_support_info`` is a stand-in, so these pin what the
builder adds — the files, the log window, the caps and the cleanup.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from datetime import datetime, timedelta
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.api.routes import support as routes
from backend.app.core.config import settings
from backend.app.services import support_pack
from backend.app.services.support_pack import PackTooLarge, build_support_pack, discard, sweep_stale


class _NoDb:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False


def _line(ts: datetime, message: str) -> str:
    return f"{ts:%Y-%m-%d %H:%M:%S},{ts.microsecond // 1000:03d} INFO [mod] {message}\n"


@pytest.fixture
def farm(tmp_path, monkeypatch):
    """A log, one printer with a push status and an MQTT recording; no database, no network."""
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    now = datetime.now()
    (log_dir / "bamdude.log").write_text(
        _line(now - timedelta(hours=30), "too old")
        + _line(now - timedelta(hours=2), "Printer-X went offline")
        + _line(now - timedelta(minutes=1), "still here"),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "log_dir", log_dir)
    monkeypatch.setattr(routes, "async_session", lambda: _NoDb())
    monkeypatch.setattr(
        routes, "collect_diagnostic_sensitive_strings", AsyncMock(return_value={"Printer-X": "[PRINTER]"})
    )
    monkeypatch.setattr("backend.app.services.bug_report.load_survey", AsyncMock(return_value=None))
    roster = routes._SupportRoster(
        printers=(SimpleNamespace(id=1, model="X1C"),),
        index_of=MappingProxyType({1: 1}),
        states=MappingProxyType({1: SimpleNamespace(raw_data={"print": {"cfg": "1"}}, firmware_version="1.0")}),
        queues=(),
    )
    monkeypatch.setattr(
        routes,
        "_build_support_info",
        AsyncMock(return_value=({"environment": {}, "printers": [], "virtual_printers": []}, roster)),
    )

    from backend.app.services.mqtt_recorder import mqtt_recorder

    recording = tmp_path / "mqtt" / "mqtt-1.log"
    recording.parent.mkdir()
    recording.write_text("raw capture\n", encoding="utf-8")
    monkeypatch.setattr(mqtt_recorder, "_files", {1: recording})
    return log_dir


def _packs_left() -> list[str]:
    root = support_pack.packs_dir()
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


def _zip(pack) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(pack.path.read_bytes()))


async def _build(**kwargs):
    kwargs.setdefault("purpose", "upload")
    kwargs.setdefault("print_state_allowed", False)
    kwargs.setdefault("print_state_scope", None)
    return await build_support_pack(**kwargs)


async def test_pack_contains_info_status_and_window_log(farm):
    pack = await _build()
    try:
        names = _zip(pack).namelist()
        assert {"support-info.json", "push-status/printer-1.json", "bamdude.log"} <= set(names)
        log = _zip(pack).read("bamdude.log").decode()
        assert "too old" not in log
        assert "[PRINTER] went offline" in log and "Printer-X" not in log
        assert "still here" in log
        info = json.loads(_zip(pack).read("support-info.json"))
        assert info["log_window"]["raw_bytes"] > 0
        assert info["log_window"]["truncated"] is False
        assert info["log_window"]["start"] is not None
        assert pack.size == pack.path.stat().st_size
        assert pack.sha256 == hashlib.sha256(pack.path.read_bytes()).hexdigest()
        # The temporary log beside the ZIP is gone; only the ZIP and the marker stay.
        assert sorted(p.name for p in pack.directory.iterdir()) == sorted([pack.path.name, support_pack.PACK_MARKER])
    finally:
        discard(pack)
    assert not pack.directory.exists()


async def test_upload_pack_never_contains_mqtt(farm):
    pack = await _build(purpose="upload", mqtt_printer_ids=[1])
    try:
        assert not any(n.startswith("mqtt/") for n in _zip(pack).namelist())
    finally:
        discard(pack)


async def test_download_pack_keeps_requested_mqtt(farm):
    pack = await _build(purpose="download", mqtt_printer_ids=[1])
    try:
        assert "mqtt/printer-1/mqtt-1.log" in _zip(pack).namelist()
    finally:
        discard(pack)


async def test_zip_cap_halves_log_then_refuses(farm):
    with pytest.raises(PackTooLarge):
        await _build(max_zip_bytes=10)
    assert _packs_left() == []


async def test_zip_cap_halving_keeps_the_newest(farm):
    now = datetime.now()
    noise = [_line(now - timedelta(minutes=500 - i), f"entry {i:03d} " + os.urandom(400).hex()) for i in range(400)]
    (farm / "bamdude.log").write_text("".join(noise), encoding="utf-8")
    whole = await _build(max_zip_bytes=None)
    whole_size = whole.size
    discard(whole)

    pack = await _build(max_zip_bytes=int(whole_size * 0.7))
    try:
        assert pack.size <= int(whole_size * 0.7)
        assert pack.log_window.truncated is True
        assert pack.log_window.reason == "zip_cap"
        log = _zip(pack).read("bamdude.log").decode()
        assert "entry 399" in log and "entry 000" not in log
    finally:
        discard(pack)


async def test_failure_removes_directory(farm, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(support_pack, "write_log_window", boom)
    with pytest.raises(RuntimeError):
        await _build()
    assert _packs_left() == []


def test_sweep_removes_only_marked_dirs():
    root = support_pack.packs_dir()
    (root / "ours").mkdir(parents=True)
    (root / "ours" / support_pack.PACK_MARKER).write_text("")
    (root / "ours" / "support-pack.zip").write_bytes(b"PK")
    (root / "theirs").mkdir()
    (root / "loose.txt").write_text("x")

    assert sweep_stale() == 1
    assert sorted(p.name for p in root.iterdir()) == ["loose.txt", "theirs"]


def test_sweep_without_a_packs_dir_is_fine():
    assert sweep_stale() == 0


@pytest.mark.parametrize(
    ("embedded", "external_service", "postgres", "expected"),
    [
        (False, False, False, "sqlite"),
        (True, False, True, "embedded_child"),
        (True, True, True, "embedded_service"),
        (False, False, True, "external_postgres"),
    ],
)
def test_database_mode_values(monkeypatch, embedded, external_service, postgres, expected):
    monkeypatch.setattr(settings, "embedded_postgres", embedded)
    monkeypatch.setattr(settings, "embedded_pg_external_service", external_service)
    monkeypatch.setattr("backend.app.core.db_dialect.is_postgres", lambda: postgres)
    assert routes.database_mode() == expected


async def test_bundle_route_streams_file_and_cleans_up(farm, monkeypatch):
    monkeypatch.setattr(routes, "_get_debug_setting", AsyncMock(return_value=(True, None)))

    response = await routes.generate_support_bundle(mqtt_printer_ids="1")
    assert _packs_left() != []  # built on disk, not in memory
    body = b"".join([chunk async for chunk in response.body_iterator])

    names = zipfile.ZipFile(io.BytesIO(body)).namelist()
    assert "bamdude.log" in names and "mqtt/printer-1/mqtt-1.log" in names
    assert response.headers["content-length"] == str(len(body))
    assert _packs_left() == []


async def test_pack_carries_the_operators_survey_sanitized(farm, monkeypatch):
    from backend.app.schemas.bug_report import EnvironmentSurvey

    survey = EnvironmentSurvey(host="other", host_other="VM beside Printer-X", front="tunnel")
    monkeypatch.setattr("backend.app.services.bug_report.load_survey", AsyncMock(return_value=survey))

    pack = await _build()
    try:
        reported = json.loads(_zip(pack).read("support-info.json"))["environment"]["reported_by_operator"]
        assert reported == {"host": "other", "host_other": "VM beside [PRINTER]", "front": "tunnel"}
    finally:
        discard(pack)


async def test_pack_without_a_survey_says_so(farm, monkeypatch):
    monkeypatch.setattr("backend.app.services.bug_report.load_survey", AsyncMock(return_value=None))

    pack = await _build()
    try:
        assert json.loads(_zip(pack).read("support-info.json"))["environment"]["reported_by_operator"] is None
    finally:
        discard(pack)
