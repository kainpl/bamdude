"""Every FTP upload of a virtual printer is written in a folder of its own.

Two uploads of one name – two slicers, or a Send and a Print sent from two windows – used to share
``upload_dir / name``: the second ``STOR`` truncated the file the first was still writing or its
handler was still reading, a failed upload unlinked the other one's file, and the first handler's
cleanup removed the second's. Each upload now lands in ``incoming/<id>/<name>``: the name stays the
file's own (the print command is matched by it), the folder is the upload's, and its FTP session
removes it once the handler has returned. A server that starts clears the folders no upload of this
process holds – what a process that died left behind.
"""

import asyncio
import os
from pathlib import Path, PurePosixPath
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services.virtual_printer import ftp_server
from backend.app.services.virtual_printer.ftp_server import VirtualPrinterFTPServer
from backend.app.services.virtual_printer.manager import VirtualPrinterInstance
from backend.tests.unit.services.test_vp_ftp_stor import _make_session, _valid_3mf_bytes


def _chunks(payload: bytes) -> list[bytes]:
    return [payload[i : i + 65536] for i in range(0, len(payload), 65536)]


def _payload(tag: bytes) -> bytes:
    """A valid 3MF whose bytes differ by ``tag``, so two uploads can be told apart."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/slice_info.config", "<config/>")
        zf.writestr("plate_1.gcode", tag * 20000)
    return buf.getvalue()


def _codes(session) -> list[int]:
    return [args[0][0] for args in session.send.call_args_list]


def _incoming(session) -> Path:
    return session.upload_dir / "incoming"


@pytest.mark.asyncio
async def test_two_uploads_of_one_name_keep_their_own_bytes(tmp_path):
    """A second upload of the name while the first one's handler still reads its file."""
    first_bytes, second_bytes = _payload(b"A"), _payload(b"B")
    seen: dict[str, tuple[Path, bytes]] = {}
    first_inside, release_first = asyncio.Event(), asyncio.Event()

    async def first_handler(path, ip):
        first_inside.set()
        await release_first.wait()
        seen["first"] = (path, path.read_bytes())

    async def second_handler(path, ip):
        seen["second"] = (path, path.read_bytes())

    first = _make_session(tmp_path, data_chunks=_chunks(first_bytes))
    first.send, first.on_file_received = AsyncMock(), first_handler
    second = _make_session(tmp_path, data_chunks=_chunks(second_bytes))
    second.send, second.on_file_received = AsyncMock(), second_handler

    first_upload = asyncio.create_task(first.cmd_STOR("Cube.gcode.3mf"))
    await asyncio.wait_for(first_inside.wait(), timeout=5)
    await second.cmd_STOR("Cube.gcode.3mf")
    release_first.set()
    await asyncio.wait_for(first_upload, timeout=5)

    assert seen["first"][1] == first_bytes
    assert seen["second"][1] == second_bytes
    assert seen["first"][0] != seen["second"][0]
    # The name is the slicer's: the print command is matched by it.
    assert seen["first"][0].name == seen["second"][0].name == "Cube.gcode.3mf"
    assert 226 in _codes(first) and 226 in _codes(second)


@pytest.mark.asyncio
async def test_a_failed_upload_leaves_the_other_upload_of_its_name_alone(tmp_path):
    first_bytes = _payload(b"A")
    seen: dict[str, bytes] = {}
    first_inside, release_first = asyncio.Event(), asyncio.Event()

    async def first_handler(path, ip):
        first_inside.set()
        await release_first.wait()
        seen["first"] = path.read_bytes()

    first = _make_session(tmp_path, data_chunks=_chunks(first_bytes))
    first.send, first.on_file_received = AsyncMock(), first_handler
    failing = _make_session(tmp_path, data_chunks=[b"X" * 65536])
    failing.send, failing.on_file_received = AsyncMock(), AsyncMock()
    reads = {"n": 0}
    read = failing._data_reader.read

    async def read_then_reset(n):
        reads["n"] += 1
        if reads["n"] == 1:
            return await read(n)
        raise OSError("connection reset")

    failing._data_reader.read = read_then_reset  # type: ignore[assignment]

    first_upload = asyncio.create_task(first.cmd_STOR("Cube.gcode.3mf"))
    await asyncio.wait_for(first_inside.wait(), timeout=5)
    await failing.cmd_STOR("Cube.gcode.3mf")
    release_first.set()
    await asyncio.wait_for(first_upload, timeout=5)

    assert 426 in _codes(failing)
    failing.on_file_received.assert_not_called()
    assert seen["first"] == first_bytes


@pytest.mark.asyncio
async def test_the_upload_folder_is_removed_once_the_handler_returns(tmp_path):
    payload = _valid_3mf_bytes()
    during: dict[str, object] = {}

    async def handler(path, ip):
        during["path"] = path
        during["bytes"] = path.read_bytes()

    session = _make_session(tmp_path, data_chunks=_chunks(payload))
    session.send, session.on_file_received = AsyncMock(), handler

    await session.cmd_STOR("Untitled.gcode.3mf")

    path = during["path"]
    assert during["bytes"] == payload
    assert path.parent.parent == _incoming(session)
    assert not path.parent.exists()
    assert list(_incoming(session).iterdir()) == []
    assert not (session.upload_dir / "Untitled.gcode.3mf").exists()
    assert not ftp_server._HELD_ARRIVALS


@pytest.mark.asyncio
async def test_a_handler_that_raises_still_leaves_no_folder(tmp_path):
    session = _make_session(tmp_path, data_chunks=_chunks(_valid_3mf_bytes()))
    session.send = AsyncMock()
    session.on_file_received = AsyncMock(side_effect=RuntimeError("handler failed"))

    await session.cmd_STOR("Untitled.gcode.3mf")

    assert list(_incoming(session).iterdir()) == []
    assert not ftp_server._HELD_ARRIVALS


@pytest.mark.asyncio
async def test_a_failed_upload_leaves_no_folder(tmp_path):
    payload = _valid_3mf_bytes()
    truncated = payload[: len(payload) - 4096]
    session = _make_session(tmp_path, data_chunks=_chunks(truncated))
    session.send, session.on_file_received = AsyncMock(), AsyncMock()

    await session.cmd_STOR("truncated.gcode.3mf")

    assert 426 in _codes(session)
    assert list(_incoming(session).iterdir()) == []
    assert not ftp_server._HELD_ARRIVALS


@pytest.mark.asyncio
async def test_a_starting_server_clears_only_folders_no_upload_holds(tmp_path):
    upload_dir = tmp_path / "uploads"
    incoming = upload_dir / "incoming"
    left = incoming / "left-by-a-dead-process"
    left.mkdir(parents=True)
    (left / "Cube.gcode.3mf").write_bytes(b"stale")
    held = incoming / "held-by-an-upload"
    held.mkdir()
    (held / "Cube.gcode.3mf").write_bytes(b"live")
    # An earlier version wrote the upload straight into the folder; such a file is never read again.
    (upload_dir / "Old.gcode.3mf").write_bytes(b"stale")
    (upload_dir / "cache").mkdir()
    (upload_dir / "cache" / "kept.bin").write_bytes(b"cache")

    server = VirtualPrinterFTPServer(
        upload_dir=upload_dir,
        access_code="deadbeef",
        cert_path=tmp_path / "cert.pem",
        key_path=tmp_path / "key.pem",
        bind_address="127.0.0.1",
        vp_name="sweep-test",
    )
    ftp_server._HELD_ARRIVALS.add(held)
    try:
        # The folders are cleared before the server's TLS is set up: stop there.
        with (
            patch(
                "backend.app.services.virtual_printer.ftp_server.ssl.SSLContext",
                side_effect=RuntimeError("stop after the sweep"),
            ),
            pytest.raises(RuntimeError, match="stop after the sweep"),
        ):
            await server.start()
    finally:
        ftp_server._HELD_ARRIVALS.discard(held)

    assert not left.exists()
    assert (held / "Cube.gcode.3mf").read_bytes() == b"live"
    assert not (upload_dir / "Old.gcode.3mf").exists()
    assert (upload_dir / "cache" / "kept.bin").read_bytes() == b"cache"


@pytest.mark.asyncio
async def test_a_leftover_that_cannot_be_removed_does_not_stop_the_server(tmp_path, caplog):
    """The sweep is best effort (review r1, F1): a file it may not delete – read-only, held by a virus
    scanner, written by another user – is logged and left, and the server goes on starting."""
    upload_dir = tmp_path / "uploads"
    (upload_dir / "incoming" / "left").mkdir(parents=True)
    (upload_dir / "incoming" / "stray.bin").write_bytes(b"stale")
    (upload_dir / "Locked.gcode.3mf").write_bytes(b"stale")
    (upload_dir / "Old.gcode.3mf").write_bytes(b"stale")
    unlink = Path.unlink

    def refuse(self, missing_ok=False):
        if self.name in ("Locked.gcode.3mf", "stray.bin"):
            raise PermissionError(13, "Access is denied", str(self))
        return unlink(self, missing_ok=missing_ok)

    server = VirtualPrinterFTPServer(
        upload_dir=upload_dir,
        access_code="deadbeef",
        cert_path=tmp_path / "cert.pem",
        key_path=tmp_path / "key.pem",
        bind_address="127.0.0.1",
        vp_name="sweep-test",
    )
    with (
        patch.object(Path, "unlink", refuse),
        patch(
            "backend.app.services.virtual_printer.ftp_server.ssl.SSLContext",
            side_effect=RuntimeError("reached TLS"),
        ),
        pytest.raises(RuntimeError, match="reached TLS"),
    ):
        await server.start()

    assert (upload_dir / "Locked.gcode.3mf").exists()
    assert not (upload_dir / "Old.gcode.3mf").exists()
    assert not (upload_dir / "incoming" / "left").exists()
    assert "Locked.gcode.3mf" in caplog.text


@pytest.mark.asyncio
async def test_a_root_entry_whose_kind_cannot_be_read_does_not_stop_the_server(tmp_path, caplog):
    """Review r2, R2-1: ``is_file`` lets EACCES / EIO / ESTALE through (a link into a folder the
    service may not open, a network share); the sweep logs it and goes on."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    (upload_dir / "Unreadable.gcode.3mf").write_bytes(b"stale")
    (upload_dir / "Old.gcode.3mf").write_bytes(b"stale")
    is_file = Path.is_file

    def refuse(self):
        if self.name == "Unreadable.gcode.3mf":
            raise PermissionError(13, "Access is denied", str(self))
        return is_file(self)

    server = VirtualPrinterFTPServer(
        upload_dir=upload_dir,
        access_code="deadbeef",
        cert_path=tmp_path / "cert.pem",
        key_path=tmp_path / "key.pem",
        bind_address="127.0.0.1",
        vp_name="sweep-test",
    )
    with (
        patch.object(Path, "is_file", refuse),
        patch(
            "backend.app.services.virtual_printer.ftp_server.ssl.SSLContext",
            side_effect=RuntimeError("reached TLS"),
        ),
        pytest.raises(RuntimeError, match="reached TLS"),
    ):
        await server.start()

    assert not (upload_dir / "Old.gcode.3mf").exists()
    assert "Unreadable.gcode.3mf" in caplog.text


@pytest.mark.asyncio
async def test_an_unreadable_upload_folder_does_not_stop_the_server(tmp_path, caplog):
    upload_dir = tmp_path / "uploads"
    (upload_dir / "incoming").mkdir(parents=True)
    iterdir = Path.iterdir

    def refuse(self):
        if self.name == "incoming":
            raise PermissionError(13, "Access is denied", str(self))
        return iterdir(self)

    server = VirtualPrinterFTPServer(
        upload_dir=upload_dir,
        access_code="deadbeef",
        cert_path=tmp_path / "cert.pem",
        key_path=tmp_path / "key.pem",
        bind_address="127.0.0.1",
        vp_name="sweep-test",
    )
    with (
        patch.object(Path, "iterdir", refuse),
        patch(
            "backend.app.services.virtual_printer.ftp_server.ssl.SSLContext",
            side_effect=RuntimeError("reached TLS"),
        ),
        pytest.raises(RuntimeError, match="reached TLS"),
    ):
        await server.start()

    assert "incoming" in caplog.text


@pytest.mark.asyncio
async def test_the_first_arrival_of_a_name_does_not_clear_the_second_ones_mark(tmp_path):
    vp = VirtualPrinterInstance(
        vp_id=1,
        name="BamDude",
        mode="file_manager",
        model="C11",
        access_code="12345678",
        serial_suffix="391800001",
        base_dir=tmp_path,
    )
    first = tmp_path / "uploads" / "1" / "incoming" / "a" / "Cube.gcode.3mf"
    second = tmp_path / "uploads" / "1" / "incoming" / "b" / "Cube.gcode.3mf"
    release = {first: asyncio.Event(), second: asyncio.Event()}

    async def save(path, ip, sender=None):
        await release[path].wait()

    with patch.object(vp, "_save_to_library", side_effect=save):
        one = asyncio.create_task(vp.on_file_received(first, "192.168.1.10"))
        two = asyncio.create_task(vp.on_file_received(second, "192.168.1.11"))
        await asyncio.sleep(0)
        assert vp.get_status()["pending_files"] == 2
        release[first].set()
        await asyncio.wait_for(one, timeout=5)
        assert vp.get_status()["pending_files"] == 1
        assert second in vp._pending_files
        release[second].set()
        await asyncio.wait_for(two, timeout=5)
    assert vp.get_status()["pending_files"] == 0


WINDOWS_ONLY = [
    "...",
    # A colon names a device (NUL:) or an NTFS stream (review r2, F1); the other characters Windows forbids.
    "NUL:",
    "nul:.3mf",
    "Cube.gcode.3mf:ads",
    "a<b.3mf",
    'a"b.3mf',
    "a|b.3mf",
    "a?b.3mf",
    "a*b.3mf",
    "a\tb.3mf",
    # Windows drops trailing dots and spaces: the file written would not bear the name handed on.
    "Cube.gcode.3mf.",
    "Cube.gcode.3mf ",
    # A drive letter: Path("A:Frame.gcode.3mf").name is "Frame.gcode.3mf" on Windows, a name the slicer never sent
    # (review r5, N1).
    "A:Frame.gcode.3mf",
    # A trailing separator: Path(arg).name is the part before it, which the slicer did not send as a name; with a
    # colon it would write an NTFS stream (review r6, F1).
    "Cube:stream/",
    "x<y.3mf/",
    "Cube.gcode.3mf\\",
    "Cube.gcode.3mf/.",
]
# Names some Windows opens as a device. Which ones, the running Windows decides for the path the upload is written
# to (reviews r4 and r5): it depends on the version and on where the name stands.
DEVICE_LIKE = ["NUL", "CON", "PRN", "AUX", "COM1", "LPT1", "CONIN$", "Con.gcode.3mf", "COM1.gcode.3mf", "nul.3mf"]


async def _refused(tmp_path, name):
    session = _make_session(tmp_path, data_chunks=[_valid_3mf_bytes()])
    session.send, session.on_file_received = AsyncMock(), AsyncMock()

    await session.cmd_STOR(name)

    assert _codes(session) == [553]
    session.on_file_received.assert_not_called()
    assert not (session.upload_dir / "incoming").exists() or list((session.upload_dir / "incoming").iterdir()) == []
    assert not ftp_server._HELD_ARRIVALS


@pytest.mark.asyncio
@pytest.mark.parametrize("on_windows", [True, False])
@pytest.mark.parametrize("name", ["..", ".", "", "/", "dir/.."])
async def test_a_name_that_is_no_file_name_is_refused(tmp_path, name, on_windows, caplog):
    """``Path(arg).name`` is ``..`` for ``..`` and empty for ``.`` or ``/``: such a STOR names no file on any system.
    It is refused with 553 before the data connection is used, nothing is written or handed on, and the log says
    why."""
    with patch.object(ftp_server, "_ON_WINDOWS", on_windows):
        await _refused(tmp_path, name)
    assert "refused" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("name", WINDOWS_ONLY)
async def test_a_name_windows_cannot_hold_is_refused_on_windows(tmp_path, name, caplog):
    with patch.object(ftp_server, "_ON_WINDOWS", True):
        await _refused(tmp_path, name)
    assert "refused" in caplog.text


@pytest.mark.asyncio
async def test_a_name_windows_opens_as_a_device_is_refused_on_windows(tmp_path, caplog):
    """Wired to Windows' own answer: whatever ``_is_windows_device`` says is a device is refused."""
    with (
        patch.object(ftp_server, "_ON_WINDOWS", True),
        patch.object(ftp_server, "_is_windows_device", lambda path: path.name == "Con.gcode.3mf"),
    ):
        await _refused(tmp_path, "Con.gcode.3mf")
    assert "device" in caplog.text


@pytest.mark.skipif(os.name != "nt", reason="asks the running Windows")
@pytest.mark.parametrize("name", DEVICE_LIKE)
def test_windows_itself_decides_which_names_are_devices(tmp_path, name):
    """Asked of the path the upload is written to – inside a folder – never of a bare name: the rule follows what
    this Windows resolves there, never a list of ours. NUL is the null device inside a folder on every Windows."""
    path = tmp_path / "incoming" / "a" / name
    is_device = os.path.abspath(path).startswith("\\\\.\\")
    assert ftp_server._is_windows_device(path) is is_device
    if name.upper() == "NUL":
        assert is_device


@pytest.mark.parametrize("name", WINDOWS_ONLY + DEVICE_LIKE)
def test_a_name_windows_cannot_hold_is_an_ordinary_file_elsewhere(name):
    """On Linux and macOS ``Con.gcode.3mf`` is an ordinary file – Bambu Studio names an upload after its project,
    and a project called «Con» sent to a server in Docker worked before (review r2, F2). Judged by the rule alone:
    this test machine may be Windows."""
    assert ftp_server._names_no_file(name, PurePosixPath(name).name, windows=False, folder=Path("incoming")) is None


@pytest.mark.asyncio
async def test_a_cache_folder_that_cannot_be_read_does_not_stop_the_server(tmp_path, caplog):
    """No upload uses ``cache`` (``CWD`` accepts any folder): a stat it cannot take – a network data folder
    answering EIO – is logged, and the server goes on starting (review r3, out of scope)."""
    upload_dir = tmp_path / "uploads"
    (upload_dir / "cache").mkdir(parents=True)
    mkdir = Path.mkdir

    def refuse(self, *args, **kwargs):
        if self.name == "cache":
            raise OSError(5, "Input/output error", str(self))
        return mkdir(self, *args, **kwargs)

    server = VirtualPrinterFTPServer(
        upload_dir=upload_dir,
        access_code="deadbeef",
        cert_path=tmp_path / "cert.pem",
        key_path=tmp_path / "key.pem",
        bind_address="127.0.0.1",
        vp_name="cache-test",
    )
    with (
        patch.object(Path, "mkdir", refuse),
        patch(
            "backend.app.services.virtual_printer.ftp_server.ssl.SSLContext",
            side_effect=RuntimeError("reached TLS"),
        ),
        pytest.raises(RuntimeError, match="reached TLS"),
    ):
        await server.start()

    assert "cache" in caplog.text


def test_an_instance_is_made_when_its_cache_folder_cannot_be(tmp_path):
    mkdir = Path.mkdir

    def refuse(self, *args, **kwargs):
        if self.name == "cache":
            raise OSError(5, "Input/output error", str(self))
        return mkdir(self, *args, **kwargs)

    with patch.object(Path, "mkdir", refuse):
        vp = VirtualPrinterInstance(
            vp_id=1,
            name="BamDude",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )
    assert vp.upload_dir.is_dir()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name", ["Cube.gcode.3mf", ".hidden.3mf", "Куб 2.gcode.3mf", "CONSOLE.3mf", "nullify.3mf", "COM10.3mf", "A.B.3mf"]
)
async def test_an_ordinary_file_name_is_taken(tmp_path, name):
    session = _make_session(tmp_path, data_chunks=_chunks(_valid_3mf_bytes()))
    session.send = AsyncMock()
    seen = {}

    async def handler(path, ip):
        seen["name"] = path.name

    session.on_file_received = handler
    await session.cmd_STOR(name)

    assert 226 in _codes(session)
    assert seen["name"] == name


@pytest.mark.asyncio
async def test_a_refusal_logs_what_the_slicer_sent(tmp_path, caplog):
    """The log names the argument, not the name Path made of it (review r6, N1)."""
    with patch.object(ftp_server, "_ON_WINDOWS", True):
        await _refused(tmp_path, "A:Frame.gcode.3mf")
    assert "'A:Frame.gcode.3mf'" in caplog.text
