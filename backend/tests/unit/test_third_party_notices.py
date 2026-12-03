"""THIRD_PARTY_NOTICES.txt: every shipped Python package with all its licence texts, or the build stops.

scripts/third_party_notices.py writes the file into the Windows installer (build.py, with the embedded Python) and
the Docker image (the Dockerfile's last RUN). These tests run it on small synthetic trees."""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "third_party_notices.py"
LICENSING = REPO / "licensing"

_spec = importlib.util.spec_from_file_location("third_party_notices", SCRIPT)
notices = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(notices)


def _dist(site: Path, name: str, version: str = "1.0", *, meta: str = "", files: dict[str, str] | None = None) -> Path:
    dist = site / f"{name.replace('-', '_')}-{version}.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n{meta}\n", "utf-8")
    for rel, text in (files or {}).items():
        path = dist / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return dist


def test_every_licence_file_of_a_package_is_included(tmp_path):
    _dist(
        tmp_path,
        "alpha",
        meta="License-Expression: Apache-2.0",
        files={"licenses/LICENSE": "apache text", "licenses/NOTICE": "notice text", "AUTHORS.rst": "authors"},
    )
    [package] = notices.python_packages([tmp_path], LICENSING, {})
    assert package["license"] == "Apache-2.0"
    assert [label for label, _ in package["texts"]] == ["AUTHORS.rst", "licenses/LICENSE", "licenses/NOTICE"]
    assert "notice text" in [text for _, text in package["texts"]]


def test_a_package_without_a_licence_text_stops_the_build(tmp_path):
    _dist(tmp_path, "has-text", files={"LICENSE": "x"})
    _dist(tmp_path, "bare-package", "2.3", meta="License: MIT")
    with pytest.raises(notices.NoticesError, match="bare-package 2.3"):
        notices.python_packages([tmp_path], LICENSING, {})


def test_a_text_kept_in_the_repository_covers_a_package_without_one(tmp_path):
    _dist(tmp_path, "zigpy_ziggurat", meta="License: Apache-2.0")
    [package] = notices.python_packages([tmp_path], LICENSING, {"zigpy-ziggurat": ["texts/Apache-2.0.txt"]})
    assert package["texts"][0][0] == "Apache-2.0.txt"
    assert "Apache License" in package["texts"][0][1]


def test_a_licence_field_holding_the_whole_text_counts(tmp_path):
    long_text = "Copyright 2016 someone\n" + "Permission is hereby granted, free of charge. " * 10
    meta = "License: " + long_text.replace("\n", "\n        ")
    _dist(tmp_path, "aioftp", meta=meta)
    [package] = notices.python_packages([tmp_path], LICENSING, {})
    assert package["texts"][0][0] == "METADATA License field"


def test_payload_texts_must_exist(tmp_path):
    spec = {
        "components": [
            {
                "name": "Thing",
                "version": "1",
                "license": "MIT",
                "platforms": ["docker"],
                "payload_texts": {"docker": ["opt/thing/LICENSE"]},
            }
        ]
    }
    with pytest.raises(notices.NoticesError, match="Thing: no opt/thing/LICENSE"):
        notices.components(spec, "docker", tmp_path, LICENSING, tmp_path / "unused.json")
    (tmp_path / "opt" / "thing").mkdir(parents=True)
    (tmp_path / "opt" / "thing" / "LICENSE").write_text("mit", encoding="utf-8")
    [component] = notices.components(spec, "docker", tmp_path, LICENSING, tmp_path / "unused.json")
    assert component["texts"] == [("opt/thing/LICENSE", "mit")]
    assert notices.components(spec, "windows", tmp_path, LICENSING, tmp_path / "unused.json") == []


def test_render_carries_the_offer_and_marks_packages_not_from_debian():
    text = notices.render(
        version="9.9.9",
        target="docker",
        offer="OFFER",
        explicit=[],
        packages=[],
        frontend="FRONTEND",
        debian=[
            {"package": "ffmpeg", "version": "7:7.1", "source": "ffmpeg", "source_version": "7:7.1", "debian": True},
            {"package": "tailscale", "version": "1.9", "source": "tailscale", "source_version": "1.9", "debian": False},
        ],
    )
    assert "OFFER" in text and "FRONTEND" in text
    assert "https://github.com/kainpl/bamdude/tree/v9.9.9" in text
    assert "ffmpeg | 7:7.1 | ffmpeg | 7:7.1\n" in text
    assert "tailscale | 1.9 | tailscale | 1.9  (not from Debian: see Components)" in text


def test_the_shipped_component_list_is_complete():
    spec = json.loads((LICENSING / "components.json").read_text(encoding="utf-8"))
    for component in spec["components"]:
        assert set(component["platforms"]) <= set(notices.PLATFORMS), component["name"]
        assert component.get("version") or component.get("version_from"), component["name"]
        for text in component.get("texts", []):
            assert (LICENSING / text).is_file(), text
    for name, texts in spec["package_texts"].items():
        if not name.startswith("_"):
            assert all((LICENSING / t).is_file() for t in texts), name
    assert (LICENSING / "texts" / "source-offer.txt").is_file()


def test_the_windows_ffmpeg_version_is_read_from_the_staged_binary(tmp_path, monkeypatch):
    """The installer takes BtbN's newest build, so the notices name what ffmpeg.exe itself reports."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "ffmpeg.exe").write_bytes(b"")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return notices.subprocess.CompletedProcess(argv, 0, "ffmpeg version N-122000-gabc1234-20261203 Copyright\n", "")

    monkeypatch.setattr(notices.subprocess, "run", fake_run)
    component = {"name": "FFmpeg", "version_from": "ffmpeg"}
    assert notices._component_version(component, Path("unused"), tmp_path) == "N-122000-gabc1234-20261203"
    assert calls == [[str(tmp_path / "bin" / "ffmpeg.exe"), "-version"]]


def test_no_staged_ffmpeg_stops_the_build(tmp_path):
    with pytest.raises(notices.NoticesError, match="ffmpeg.exe"):
        notices._component_version({"name": "FFmpeg", "version_from": "ffmpeg"}, Path("unused"), tmp_path)
