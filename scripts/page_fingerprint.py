#!/usr/bin/env python3
"""The fingerprint of a built page and the headers it is served with, as a farm works them out
(``services/remote_access/page.py``, ``core/page_headers.py``).

python scripts/page_fingerprint.py [static]
"""

import json
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if __name__ == "__main__":
    app = ROOT / "backend/app"
    read_page = runpy.run_path(str(app / "services/remote_access/page.py"))["read_page"]
    page_headers = runpy.run_path(str(app / "core/page_headers.py"))["page_headers"]
    page = read_page(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "static")
    headers = page_headers(nonce=None, frame_ancestors="frame-ancestors 'none';")
    told = {"fingerprint": page.fingerprint, "files": dict(page.files), "headers": headers}
    json.dump(told, sys.stdout, indent=1)
