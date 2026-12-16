"""The Slice dialog names the same program keys the server refuses.

`process_overrides.REFUSED_KEYS` is the server's word on the keys whose value is
a program or plugin to run: neither the slice request's own values nor the
file's own settings carry one (`apply_design_overrides`). The dialog mirrors the
list (`PROGRAM_KEYS` in `frontend/src/lib/slicerSettings.ts`) so it says a ticked
file value of one is never sent instead of counting it as carried. A key added on
one side only fails here.
"""

import re
from pathlib import Path

from backend.app.services.process_overrides import REFUSED_KEYS

ROOT = Path(__file__).resolve().parents[3]
SOURCE = (ROOT / "frontend/src/lib/slicerSettings.ts").read_text(encoding="utf-8")


def _program_keys() -> set[str]:
    match = re.search(r"export const PROGRAM_KEYS[^=]*=\s*\[([^\]]*)\]", SOURCE)
    assert match, "PROGRAM_KEYS is not an array literal in slicerSettings.ts"
    return set(re.findall(r"'([^']+)'", match.group(1)))


def test_the_dialog_names_the_keys_the_server_refuses():
    assert _program_keys() == set(REFUSED_KEYS)
