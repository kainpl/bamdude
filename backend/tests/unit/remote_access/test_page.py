"""One page has one fingerprint, whatever system it was built or checked out on."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from backend.app.core.page_headers import page_headers
from backend.app.services.remote_access.page import read_page

ROOT = Path(__file__).resolve().parents[4]

INDEX = b"""<!doctype html>\n<script type="module" src="/assets/index-aaaaaaaa.js"></script>
<link rel="stylesheet" href="/assets/index-bbbbbbbb.css">\n<script src="/sw-register.js"></script>\n"""


@pytest.fixture
def static(tmp_path):
    def make(name: str, *, line_end: bytes = b"\n", backwards: bool = False) -> Path:
        files = {
            "index.html": INDEX,
            "sw.js": b"one\ntwo\n",
            "assets/index-aaaaaaaa.js": b"let a\nlet b\n",
            "assets/index-bbbbbbbb.css": b"a{}\n",
            "img/brand/mark.svg": b"<svg>\n</svg>\n",
            "img/picture.png": b"\x89PNG\r\n\x1a\n",
            "vite.svg": b"not served",
        }
        folder = tmp_path / name
        for path, body in sorted(files.items(), reverse=backwards):
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body if path.endswith(".png") else body.replace(b"\n", line_end))
        return folder

    return make


def test_line_ends_and_the_order_of_the_disk_do_not_matter(static):
    unix, windows = static("unix"), static("windows", line_end=b"\r\n", backwards=True)
    assert read_page(unix) == read_page(windows)


def test_what_a_browser_gets_is_what_is_counted(static):
    page = read_page(static("page"))
    assert sorted(page.files) == [
        "assets/index-aaaaaaaa.js",
        "assets/index-bbbbbbbb.css",
        "img/brand/mark.svg",
        "img/picture.png",
        "index.html",
        "sw.js",
    ]
    assert page.entry == ("/assets/index-aaaaaaaa.js", "/assets/index-bbbbbbbb.css")


@pytest.mark.parametrize(
    "change",
    [
        lambda page: (page / "assets/index-aaaaaaaa.js").write_bytes(b"let a\nlet c\n"),
        lambda page: (page / "img/picture.png").write_bytes(b"\x89PNG\n\x1a\n"),
        lambda page: (page / "assets/more.js").write_bytes(b""),
        lambda page: (page / "sw.js").unlink(),
        lambda page: (page / "sw.js").rename(page / "sw-register.js"),
    ],
    ids=["a character", "a picture's line end", "one more", "one less", "another name"],
)
def test_any_other_page_has_another_fingerprint(static, change):
    before, folder = read_page(static("before")), static("after")
    change(folder)
    assert read_page(folder).fingerprint != before.fingerprint


def test_the_script_says_what_the_farm_says(static):
    folder = static("page")
    said = subprocess.run(
        [sys.executable, ROOT / "scripts" / "page_fingerprint.py", folder], capture_output=True, text=True, check=True
    )
    page = read_page(folder)
    told = json.loads(said.stdout)
    headers = told.pop("headers")
    assert told == {"fingerprint": page.fingerprint, "files": dict(page.files)}
    assert headers == page_headers(nonce=None, frame_ancestors="frame-ancestors 'none';")


def test_the_page_of_this_checkout():
    if not (ROOT / "static" / "index.html").exists():
        pytest.skip("no frontend bundle in this image")
    page = read_page(ROOT / "static")
    assert page.entry and all(path[1:] in page.files for path in page.entry)
