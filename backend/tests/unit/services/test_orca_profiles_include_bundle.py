"""The include walker's left-out keys over real profile bundles (G01·П1).

The farm walks OrcaSlicer's profile tree, and Orca's loader keeps only the keys of its default
preset: a one-entry template value Orca has no option for never applies, so the walker leaves it
out (``orca_profiles._ONE_ENTRY_KEYS_ORCA_LACKS``). Over a bundle's ``fdm_filament_template_*``
– Orca's own, or Bambu Studio's, whose templates Orca's tree takes over – every one-entry key
Orca has no option for must be in that set, or the walker would apply it unnoticed.

Skipped without the references; run it after refreshing them::

    BAMDUDE_ORCA_SOURCE=<OrcaSlicer checkout>
    BAMDUDE_PROFILE_BUNDLES=<OrcaSlicer>/resources/profiles/BBL<os.pathsep><BambuStudio>/resources/profiles/BBL
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from backend.app.services.orca_profiles import _ONE_ENTRY_KEYS_ORCA_LACKS, _TEMPLATE_IDENTITY_KEYS

ORCA_SOURCE = os.environ.get("BAMDUDE_ORCA_SOURCE")
BUNDLES = [Path(p) for p in os.environ.get("BAMDUDE_PROFILE_BUNDLES", "").split(os.pathsep) if p]

pytestmark = pytest.mark.skipif(
    not ORCA_SOURCE or not BUNDLES, reason="BAMDUDE_ORCA_SOURCE and BAMDUDE_PROFILE_BUNDLES name no references"
)


def _orca_options() -> set[str]:
    source = (Path(ORCA_SOURCE) / "src" / "libslic3r" / "PrintConfig.cpp").read_text(encoding="utf-8")
    return set(re.findall(r'this->add(?:_nullable)?\("([A-Za-z0-9_]+)"', source))


@pytest.mark.parametrize("bundle", BUNDLES, ids=str)
def test_every_one_entry_template_key_orca_lacks_is_left_out(bundle):
    options = _orca_options()
    assert len(options) > 500, "PrintConfig.cpp was not read as Orca's option list"
    templates = sorted((bundle / "filament").glob("fdm_filament_template_*.json"))
    assert templates, f"{bundle} holds no filament templates"
    applied = []
    for path in templates:
        for key, value in json.loads(path.read_text(encoding="utf-8")).items():
            one_entry = not isinstance(value, list) or len(value) == 1
            if key in _TEMPLATE_IDENTITY_KEYS or not one_entry or key in options:
                continue
            if key not in _ONE_ENTRY_KEYS_ORCA_LACKS:
                applied.append(f"{path.name}: {key}")
    assert applied == []
