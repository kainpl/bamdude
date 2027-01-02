"""The slicer service BamDude ships for an installed slicer is the file that was vendored, whole."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.app.services.local_slicer.bundle import DIRECTORY, BundleMismatch, verified_bundle
from backend.app.services.slicer_api import REQUIRED_SIDECAR_VERSION

REPO = Path(__file__).resolve().parents[3]


def test_the_shipped_file_is_the_recorded_one_and_new_enough():
    bundle = verified_bundle()
    assert bundle.path.name == "slicer-wrapper.mjs"
    assert bundle.sidecar_version >= REQUIRED_SIDECAR_VERSION
    assert len(bundle.commit) == 40


@pytest.mark.parametrize("said", [9, "9", "1.10", None])
def test_a_manifest_that_names_no_version_is_refused(tmp_path, said):
    copy = tmp_path / "slicer_wrapper"
    shutil.copytree(DIRECTORY, copy)
    manifest = json.loads((copy / "manifest.json").read_text(encoding="utf-8"))
    (copy / "manifest.json").write_text(json.dumps({**manifest, "sidecar_version": said}), encoding="utf-8")
    with pytest.raises(BundleMismatch, match="cannot be read"):
        verified_bundle(copy)


def test_a_changed_or_missing_file_is_refused(tmp_path):
    copy = tmp_path / "slicer_wrapper"
    shutil.copytree(DIRECTORY, copy)
    (copy / "slicer-wrapper.mjs").open("ab").write(b"\n")
    with pytest.raises(BundleMismatch, match="not the file"):
        verified_bundle(copy)
    (copy / "slicer-wrapper.mjs").unlink()
    with pytest.raises(BundleMismatch, match="cannot be read"):
        verified_bundle(copy)


def test_the_notices_carry_the_licence_of_every_package_inside():
    packages = json.loads((DIRECTORY / "manifest.json").read_text(encoding="utf-8"))["packages"]
    notices = (DIRECTORY / "LICENSES.txt").read_text(encoding="utf-8")
    assert len(packages) > 50
    assert [p["name"] for p in packages if f"{p['name']} {p['version']} – {p['license']}" not in notices] == []
    [component] = [
        c
        for c in json.loads((REPO / "licensing" / "components.json").read_text(encoding="utf-8"))["components"]
        if c.get("version_from") == "slicer_wrapper"
    ]
    assert component["payload_texts"] == ["app/backend/app/data/slicer_wrapper/LICENSES.txt"]


def test_a_windows_clone_does_not_convert_its_line_ends():
    answer = subprocess.run(
        ["git", "check-attr", "text", "backend/app/data/slicer_wrapper/slicer-wrapper.mjs"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    if answer.returncode != 0:
        pytest.skip("not a git checkout")
    assert answer.stdout.strip().endswith("text: unset")
