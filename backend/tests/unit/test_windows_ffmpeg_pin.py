"""The Windows installer's ffmpeg is one named build, checked by its sha256, and the notices name the same one.

build.py takes the archive from BamDude's own release (BtbN deletes its dated builds) and refuses other bytes, a
cached archive included. licensing/components.json tells the user which FFmpeg it is and where its source is: a new
pin that forgot the notices would ship a GPL binary described as another version."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
BUILD = REPO / "installers" / "windows" / "build.py"

_spec = importlib.util.spec_from_file_location("windows_build", BUILD)
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


def test_the_pin_is_one_named_archive_on_bamdudes_own_release():
    assert re.fullmatch(r"[0-9a-f]{64}", build.FFMPEG_SHA256)
    assert (
        f"https://github.com/kainpl/bamdude/releases/download/ffmpeg-win64-n{build.FFMPEG_VERSION}/{build.FFMPEG_ARCHIVE}"
    ) == build.FFMPEG_URL
    assert f"n{build.FFMPEG_VERSION}-win64-gpl" in build.FFMPEG_ARCHIVE


def test_the_notices_name_the_pinned_ffmpeg():
    spec = json.loads((REPO / "licensing" / "components.json").read_text(encoding="utf-8"))
    [ffmpeg] = [c for c in spec["components"] if c["name"] == "FFmpeg"]
    assert ffmpeg["version"] == build.FFMPEG_VERSION
    assert f"ffmpeg-{build.FFMPEG_VERSION}.tar.xz" in ffmpeg["source"]
    assert f"releases/tag/ffmpeg-win64-n{build.FFMPEG_VERSION}" in ffmpeg["source"]
    assert ffmpeg["license"].startswith("GPL-3.0")


def _fake_download(payload: bytes, calls: list):
    def fake(url, dest):
        calls.append(url)
        if not dest.exists():
            dest.write_bytes(payload)
        return dest

    return fake


def test_a_cached_archive_with_other_bytes_is_fetched_again(tmp_path, monkeypatch):
    good = b"the pinned archive"
    dest = tmp_path / "ffmpeg.zip"
    dest.write_bytes(b"an older pin's archive")
    calls = []
    monkeypatch.setattr(build, "download", _fake_download(good, calls))
    sha = build.hashlib.sha256(good).hexdigest()
    assert build.download_verified("https://example/ffmpeg.zip", dest, sha) == dest
    assert dest.read_bytes() == good and calls == ["https://example/ffmpeg.zip"]


def test_a_fetched_archive_with_other_bytes_stops_the_build(tmp_path, monkeypatch):
    dest = tmp_path / "ffmpeg.zip"
    monkeypatch.setattr(build, "download", _fake_download(b"something else", []))
    with pytest.raises(RuntimeError, match="is not the pinned"):
        build.download_verified("https://example/ffmpeg.zip", dest, "0" * 64)
    assert not dest.exists()
