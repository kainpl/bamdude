#!/usr/bin/env python3
"""Take the one-file slicer service from a checkout of kainpl/orca-slicer-api into BamDude.

    python scripts/vendor_slicer_wrapper.py ../orca-slicer-api

BamDude runs this file for a slicer installed on the same computer (services/local_slicer). The checkout must be
clean and its commit pushed: the notices name that commit as the source of what BamDude ships (AGPL-3.0). Run
``npm ci`` in the checkout first; the same commit always gives the same bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "backend" / "app" / "data" / "slicer_wrapper"
REPOSITORY = "https://github.com/kainpl/orca-slicer-api"
BUNDLE, LICENCES, FACTS = "slicer-wrapper.mjs", "LICENSES.txt", "slicer-wrapper.json"


def _git(checkout: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=checkout, check=True, capture_output=True, text=True).stdout.strip()


def vendor(checkout: Path, target: Path = TARGET) -> dict:
    if dirty := _git(checkout, "status", "--porcelain"):
        raise SystemExit(f"{checkout} has uncommitted changes:\n{dirty}")
    commit = _git(checkout, "rev-parse", "HEAD")
    node = shutil.which("node")
    if node is None:
        raise SystemExit("Node.js is needed to pack the service")
    with tempfile.TemporaryDirectory() as scratch:
        built = Path(scratch)
        subprocess.run([node, "scripts/bundle-native.mjs", str(built)], cwd=checkout, check=True)
        bundle = (built / BUNDLE).read_bytes()
        facts = json.loads((built / FACTS).read_text(encoding="utf-8"))
        licences = (built / LICENCES).read_bytes()
    manifest = {
        "file": BUNDLE,
        "bytes": len(bundle),
        "sha256": hashlib.sha256(bundle).hexdigest(),
        "sidecar_version": facts["sidecar_version"],
        "repository": REPOSITORY,
        "commit": commit,
        "packages": facts["packages"],
    }
    target.mkdir(parents=True, exist_ok=True)
    (target / BUNDLE).write_bytes(bundle)
    (target / LICENCES).write_bytes(licences)
    (target / "manifest.json").write_bytes((json.dumps(manifest, indent=2) + "\n").encode())
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("checkout", type=Path)
    done = vendor(parser.parse_args().checkout.resolve())
    print(f"slicer service {done['sidecar_version']} from {done['commit'][:12]}: {done['bytes']} bytes")
    sys.exit(0)
