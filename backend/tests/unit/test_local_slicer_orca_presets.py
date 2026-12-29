"""OrcaSlicer's presets come from its own release's archive, whole or not at all."""

import http.client
import http.server
import io
import tarfile
import threading

import pytest

from backend.app.services.local_slicer import orca_presets
from backend.app.services.local_slicer.orca_presets import Cancelled, PresetsFailed, download, installed_presets

TOP = "OrcaSlicer-2.5.4/resources/profiles/"
GOOD = {
    "OrcaSlicer-2.5.4/README.md": b"readme",
    TOP + "BBL.json": b"{}",
    TOP + "BBL/machine/Bambu Lab X1.json": b'{"name": "X1"}',
    TOP + "BBL/cover.png": b"picture",
    TOP + "OrcaFilamentLibrary.json": b"{}",
    TOP + "OrcaFilamentLibrary/filament/PLA.json": b'{"name": "PLA"}',
    TOP + "Creality/machine/K1.json": b"{}",
}


def archive(files, extra=()):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
        for member in extra:
            tar.addfile(member)
    return out.getvalue()


@pytest.fixture
def github():
    """A web server of our own; ``serve(status, body, promised)`` sets its one answer."""
    answer = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            answer["asked"] = self.path
            self.send_response(answer["status"])
            self.send_header("Content-Length", str(answer["promised"] or len(answer["body"])))
            self.end_headers()
            self.wfile.write(answer["body"])

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()

    def serve(status=200, body=b"", promised=None):
        answer.update(status=status, body=body, promised=promised)
        return answer

    serve.source = f"http://127.0.0.1:{server.server_port}/v{{version}}"
    yield serve
    server.shutdown()
    server.server_close()


def fetch(github, root, version="2.5.4", progress=lambda done: None, cancelled=None):
    return download(root, version, progress, cancelled or threading.Event(), source=github.source)


def left(root):
    home = root / "orca-presets"
    return sorted(entry.name for entry in home.iterdir()) if home.exists() else []


def test_only_the_two_trees_presets_are_kept(github, tmp_path):
    asked = github(body=archive(GOOD))
    seen = []
    assert installed_presets(tmp_path, "2.5.4") is None
    folder = fetch(github, tmp_path, progress=seen.append)
    assert asked["asked"] == "/v2.5.4"
    assert folder == installed_presets(tmp_path, "2.5.4")
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()) == [
        "BBL.json",
        "BBL/machine/Bambu Lab X1.json",
        "OrcaFilamentLibrary.json",
        "OrcaFilamentLibrary/filament/PLA.json",
    ]
    assert seen[-1] == len(archive(GOOD))
    assert left(tmp_path) == ["2.5.4"]


@pytest.mark.parametrize(
    ("status", "body", "promised", "reason"),
    [
        (404, b"", None, "no_release"),  # a nightly build has no tag
        (503, b"", None, "offline"),
        (200, b"<html>not an archive</html>", None, "invalid"),
        (200, archive(GOOD)[:-60], 10_000_000, "offline"),  # broke off on the way
        (200, archive({k: v for k, v in GOOD.items() if "OrcaFilamentLibrary/" not in k}), None, "invalid"),
        (200, archive({**GOOD, TOP + "BBL/../../../../evil.json": b"{}"}), None, "invalid"),
        (200, archive({**GOOD, TOP + "BBL/a\\..\\evil.json": b"{}"}), None, "invalid"),
        (200, archive({**GOOD, TOP + "BBL/C:evil.json": b"{}"}), None, "invalid"),
    ],
)
def test_a_failure_has_its_reason_and_leaves_nothing(github, tmp_path, status, body, promised, reason):
    github(status, body, promised)
    with pytest.raises(PresetsFailed) as failed:
        fetch(github, tmp_path)
    assert failed.value.reason == reason
    assert left(tmp_path) == []
    assert not list(tmp_path.rglob("evil*"))


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE])
def test_a_link_among_the_presets_fails_the_whole_archive(github, tmp_path, kind):
    link = tarfile.TarInfo(TOP + "BBL/machine/link.json")
    link.type, link.linkname = kind, "/etc/passwd"
    github(body=archive(GOOD, [link]))
    with pytest.raises(PresetsFailed, match="regular file"):
        fetch(github, tmp_path)


@pytest.mark.parametrize("limit", ["READ_LIMIT", "UNPACKED_LIMIT", "WRITTEN_LIMIT", "FILE_LIMIT", "FILES_LIMIT"])
def test_every_limit_holds(github, tmp_path, monkeypatch, limit):
    monkeypatch.setattr(orca_presets, limit, 1)
    github(body=archive(GOOD))
    with pytest.raises(PresetsFailed) as failed:
        fetch(github, tmp_path)
    assert failed.value.reason == "invalid"


def test_no_connection_and_a_full_disk(github, tmp_path, monkeypatch):
    with pytest.raises(PresetsFailed) as failed:
        download(tmp_path, "2.5.4", lambda _: None, threading.Event(), source="http://127.0.0.1:1/{version}")
    assert failed.value.reason == "offline"

    def nonsense(*_, **__):
        raise http.client.BadStatusLine("not a web server")

    with monkeypatch.context() as patched, pytest.raises(PresetsFailed) as failed:
        patched.setattr(orca_presets.urllib.request, "urlopen", nonsense)
        fetch(github, tmp_path)
    assert failed.value.reason == "offline"

    def full(self, _content):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("pathlib.Path.write_bytes", full)
    github(body=archive(GOOD))
    with pytest.raises(PresetsFailed) as failed:
        fetch(github, tmp_path)
    assert failed.value.reason == "disk"


def test_a_stop_ends_the_download(github, tmp_path):
    github(body=archive(GOOD))
    stop = threading.Event()
    stop.set()
    with pytest.raises(Cancelled):
        fetch(github, tmp_path, cancelled=stop)
    assert left(tmp_path) == []


def test_other_versions_go_once_the_new_one_is_used(github, tmp_path):
    github(body=archive(GOOD))
    fetch(github, tmp_path, "2.5.4")
    fetch(github, tmp_path, "2.5.5")
    (tmp_path / "orca-presets" / ".broken").mkdir()
    orca_presets.keep_only(tmp_path, "2.5.5")
    assert left(tmp_path) == ["2.5.5"]
