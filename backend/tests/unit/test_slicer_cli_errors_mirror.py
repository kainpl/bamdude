"""The mirror of the slicers' CLI error tables is the one the sidecar runs.

``data/slicer_cli_errors.json`` names every number of Bambu Studio's and
OrcaSlicer's CLI with its constant and its table text, taken from the tags the
sidecar builds (``slicer-api/.env.example``, ``slicer-api/docker-compose.yml``).
BamDude chooses its sentence for a refusal by the constant's NAME
(``services/slicer_cli_refusals``): ``-25`` is one thing in Bambu Studio and
another in OrcaSlicer. Raising a slicer version without taking the mirror again
fails here, in CI, before a person reads a sentence meant for another number.

Failing here means: ``python scripts/snapshot_slicer_cli_errors.py`` (it reads
``references/BambuStudio`` and ``references/OrcaSlicer`` at the pinned tags).
"""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import snapshot_slicer_cli_errors as snapshot_tool  # noqa: E402

MIRROR = ROOT / "backend" / "app" / "data" / "slicer_cli_errors.json"


def _mirror() -> dict:
    return json.loads(MIRROR.read_text(encoding="utf-8"))


def _pins(text: str, pattern: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in re.finditer(pattern, text, re.MULTILINE)}


def test_mirror_tags_match_the_pinned_sidecar_versions():
    env = _pins((ROOT / "slicer-api" / ".env.example").read_text(encoding="utf-8"), r"^(\w+_VERSION)=(\S+)$")
    compose = _pins(
        (ROOT / "slicer-api" / "docker-compose.yml").read_text(encoding="utf-8"), r"\$\{(\w+_VERSION):-([^}]+)\}"
    )
    assert env["BAMBU_VERSION"] == compose["BAMBU_VERSION"]
    assert env["ORCA_VERSION"] == compose["ORCA_VERSION"]
    mirror = _mirror()
    assert mirror["bambu"]["tag"] == "v" + env["BAMBU_VERSION"]
    assert mirror["orca"]["tag"] == "v" + env["ORCA_VERSION"]


def test_mirror_numbers_and_names():
    mirror = _mirror()
    bambu, orca = mirror["bambu"]["errors"], mirror["orca"]["errors"]
    assert len(bambu) == 51
    assert len(orca) == 49
    assert bambu["-25"]["name"] == "CLI_3MF_FEATURE_NOT_SUPPORTED"
    assert orca["-25"]["name"] == "CLI_EXPORT_STATISTICS_ERROR"
    assert "-69" in orca and "-69" not in bambu
    for only_bambu in ("-103", "-104", "-105"):
        assert only_bambu in bambu and only_bambu not in orca
    for table in (bambu, orca):
        assert table["-21"]["name"] == "CLI_OBJECT_ARRANGE_FAILED"
        assert table["-100"]["name"] == "CLI_SLICING_ERROR"
        assert table["-101"]["name"] == "CLI_GCODE_PATH_CONFLICTS"
        assert table["-101"]["text"].startswith(" ")
        assert all(entry["text"] for entry in table.values())


def test_mirror_equals_the_snapshot():
    references = snapshot_tool.references_dir()
    if references is None:
        pytest.skip("references/BambuStudio and references/OrcaSlicer are not checked out here")
    assert _mirror() == snapshot_tool.snapshot(references)
