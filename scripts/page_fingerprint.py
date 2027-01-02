#!/usr/bin/env python3
"""The fingerprint of a built page, as a farm works it out (``services/remote_access/page.py``).

python scripts/page_fingerprint.py [static]
"""

import json
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if __name__ == "__main__":
    read_page = runpy.run_path(str(ROOT / "backend/app/services/remote_access/page.py"))["read_page"]
    page = read_page(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "static")
    json.dump({"fingerprint": page.fingerprint, "files": dict(page.files)}, sys.stdout, indent=1)
