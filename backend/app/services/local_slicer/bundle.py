"""The slicer service BamDude ships: the file scripts/vendor_slicer_wrapper.py recorded, or nothing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from backend.app.services.slicer_api import SidecarVersion

DIRECTORY = Path(__file__).resolve().parents[2] / "data" / "slicer_wrapper"


class BundleMismatch(RuntimeError):
    """The file is absent or is not the one the manifest records."""


@dataclass(frozen=True)
class Bundle:
    path: Path
    sidecar_version: SidecarVersion
    commit: str


def verified_bundle(directory: Path = DIRECTORY) -> Bundle:
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        path = directory / manifest["file"]
        content = path.read_bytes()
        version = SidecarVersion.parse(manifest["sidecar_version"])
        if version is None:
            raise ValueError("no version")
        found = Bundle(path=path, sidecar_version=version, commit=manifest["commit"])
        recorded = manifest["sha256"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BundleMismatch(f"the slicer service cannot be read: {type(exc).__name__}") from exc
    if hashlib.sha256(content).hexdigest() != recorded:
        raise BundleMismatch(f"{path.name} is not the file its manifest records")
    return found
