#!/usr/bin/env python3
"""Take the slicers' CLI error tables into ``backend/app/data/slicer_cli_errors.json``.

Each slicer's CLI exits with a number from ``src/libslic3r/Utils.hpp``
(``#define CLI_…``) and writes the text of its ``cli_errors`` table into
result.json. BamDude chooses its own sentence for a refusal by the number's
constant name (``services/slicer_cli_refusals``), so it keeps both, per slicer,
at the tags the sidecar builds (``slicer-api/.env.example``):

    {"bambu": {"tag": "v02.09.02.65", "errors": {"-1": {"name": "CLI_ENVIRONMENT_ERROR", "text": "…"}}},
     "orca": {"tag": "v2.5.4", "errors": {…}}}

Read from the reference checkouts with ``git show <tag>:<path>``, never their
working trees. Only numbers the table names are kept: a ``#define`` the table
has no text for is no exit the CLI makes.

    python scripts/snapshot_slicer_cli_errors.py           # write the mirror
    python scripts/snapshot_slicer_cli_errors.py --check   # exit 1 when it differs

``BAMDUDE_REFERENCES`` names the folder holding ``BambuStudio`` and
``OrcaSlicer``; by default the first folder above this script that has them.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIRROR = ROOT / "backend" / "app" / "data" / "slicer_cli_errors.json"

# slicer → (checkout under references/, version variable of slicer-api/.env.example, source of the table)
SLICERS = {
    "bambu": ("BambuStudio", "BAMBU_VERSION", "src/BambuStudio.cpp"),
    "orca": ("OrcaSlicer", "ORCA_VERSION", "src/OrcaSlicer.cpp"),
}

_DEFINE = re.compile(r"^\s*#define\s+(CLI_\w+)\s+(-?\d+)\b", re.MULTILINE)
_TABLE = re.compile(r"cli_errors\s*=\s*\{(.*?)^\s*\};", re.MULTILINE | re.DOTALL)
_ENTRY = re.compile(r'^\s*\{\s*(CLI_\w+)\s*,\s*((?:"(?:[^"\\]|\\.)*"\s*)+)\}', re.MULTILINE)
_LITERAL = re.compile(r'"((?:[^"\\]|\\.)*)"')
_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "'": "'"}


def references_dir() -> Path | None:
    """The folder holding the BambuStudio and OrcaSlicer checkouts, or None."""
    named = os.environ.get("BAMDUDE_REFERENCES")
    if named:
        return Path(named) if (Path(named) / "BambuStudio").is_dir() else None
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "references"
        if (candidate / "BambuStudio").is_dir() and (candidate / "OrcaSlicer").is_dir():
            return candidate
    return None


def pinned_versions() -> dict[str, str]:
    """``BAMBU_VERSION`` / ``ORCA_VERSION`` of ``slicer-api/.env.example``."""
    text = (ROOT / "slicer-api" / ".env.example").read_text(encoding="utf-8")
    return dict(re.findall(r"^(\w+_VERSION)=(\S+)$", text, re.MULTILINE))


def _show(checkout: Path, tag: str, path: str) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), "show", f"{tag}:{path}"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout


def _unescape(literal: str) -> str:
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), literal)


def _table(checkout: Path, tag: str, source: str) -> dict[str, dict[str, str]]:
    numbers = {name: int(number) for name, number in _DEFINE.findall(_show(checkout, tag, "src/libslic3r/Utils.hpp"))}
    block = _TABLE.search(_show(checkout, tag, source))
    if block is None:
        raise SystemExit(f"{checkout.name} {tag}: no cli_errors table in {source}")
    errors: dict[str, dict[str, str]] = {}
    for name, literals in _ENTRY.findall(block.group(1)):
        if name not in numbers:
            raise SystemExit(f"{checkout.name} {tag}: {name} is in the table but has no #define")
        text = "".join(_unescape(part) for part in _LITERAL.findall(literals))
        errors[str(numbers[name])] = {"name": name, "text": text}
    return dict(sorted(errors.items(), key=lambda item: -int(item[0])))


def snapshot(references: Path) -> dict:
    """The mirror as the pinned tags define it."""
    versions = pinned_versions()
    mirror = {}
    for slicer, (checkout, variable, source) in SLICERS.items():
        tag = "v" + versions[variable]
        mirror[slicer] = {"tag": tag, "errors": _table(references / checkout, tag, source)}
    return mirror


def render(mirror: dict) -> str:
    return json.dumps(mirror, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when the mirror differs from the tags")
    args = parser.parse_args(argv)
    references = references_dir()
    if references is None:
        print("references/BambuStudio and references/OrcaSlicer not found (set BAMDUDE_REFERENCES)", file=sys.stderr)
        return 2
    text = render(snapshot(references))
    if args.check:
        same = MIRROR.is_file() and MIRROR.read_text(encoding="utf-8") == text
        print("mirror is current" if same else "mirror differs: run scripts/snapshot_slicer_cli_errors.py")
        return 0 if same else 1
    MIRROR.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {MIRROR.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
