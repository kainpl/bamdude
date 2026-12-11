"""Comprehensive FTP test suite for BambuFTPClient.

Tests against a real mock implicit FTPS server, covering:
- Connection (auth, SSL modes, timeout, caching)
- File listing
- Download (bytes, to_file, 0-byte regression)
- Upload (chunked transfer, progress, error codes)
- Delete
- File size
- Storage info (AVBL, directory scan, diagnose_storage)
- Model-specific behavior (X1C prot_p, A1 prot_c fallback)
- Async wrappers
- Failure injection scenarios (regressions for 0.1.8 bugs)
"""

import time
from pathlib import Path

import pytest

from backend.app.services.bambu_ftp import (
    BambuFTPClient,
    FileNotOnPrinterError,
    delete_file_async,
    download_file_async,
    download_file_try_paths_async,
    list_files_async,
    upload_file_async,
    with_ftp_retry,
)

# Brief delay to allow pyftpdlib to flush uploaded files to disk.
# Needed because upload_file() skips voidresp() for all models,
# so the server may still be processing the data channel close event.
_UPLOAD_FLUSH_DELAY = 0.3


def _wait_for_server_file(ftp_server, relative_path: str, expected: bytes, timeout: float = 5.0) -> None:
    """Poll the mock server's on-disk filesystem until the uploaded file
    matches the expected bytes (or timeout elapses).

    pyftpdlib uses asynchat to service the data channel and occasionally
    finishes the control-channel 226 response before the last data buffer
    has been flushed to the file on disk, especially under test-harness
    load / xdist parallelism. Polling instead of a fixed sleep keeps the
    fast path fast while avoiding flaky failures on slower machines.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ftp_server.file_exists(relative_path):
            try:
                on_disk = ftp_server.read_file(relative_path)
            except OSError:
                on_disk = None
            if on_disk == expected:
                return
        time.sleep(0.05)
    # Last-ditch: fall through to the assertion in the caller so we still
    # get a helpful diff if it never matched.


# ---------------------------------------------------------------------------
# TestConnection
# ---------------------------------------------------------------------------
class TestConnection:
    """Tests for FTP connect/disconnect behavior."""

    def test_connect_success(self, ftp_client_factory):
        """Successful implicit FTPS connection and login."""
        client = ftp_client_factory()
        assert client.connect() is True
        client.disconnect()

    def test_connect_wrong_access_code(self, ftp_client_factory):
        """Wrong access code returns False."""
        client = ftp_client_factory(access_code="wrongcode")
        assert client.connect() is False

    def test_connect_unreachable_host(self, ftp_server):
        """Unreachable host returns False."""
        client = BambuFTPClient(
            ip_address="192.0.2.1",  # TEST-NET, guaranteed unreachable
            access_code="12345678",
            timeout=1.0,
            printer_model="X1C",
        )
        client.FTP_PORT = ftp_server.port
        assert client.connect() is False

    def test_connect_timeout(self, ftp_server):
        """Very short timeout triggers timeout error."""
        client = BambuFTPClient(
            ip_address="192.0.2.1",
            access_code="12345678",
            timeout=0.001,  # Extremely short
            printer_model="X1C",
        )
        client.FTP_PORT = ftp_server.port
        assert client.connect() is False

    def test_disconnect_clean(self, ftp_client_factory):
        """Clean disconnect after successful connect."""
        client = ftp_client_factory()
        client.connect()
        client.disconnect()
        assert client._ftp is None

    def test_disconnect_without_connect(self, ftp_client_factory):
        """Disconnect without connect does not raise."""
        client = ftp_client_factory()
        client.disconnect()  # Should not raise
        assert client._ftp is None

    def test_x1c_uses_prot_p(self, ftp_client_factory):
        """X1C model connects with prot_p (protected data channel)."""
        client = ftp_client_factory(printer_model="X1C")
        assert client.connect() is True
        assert client._should_use_prot_c() is False
        client.disconnect()

    def test_a1_defaults_prot_p(self, ftp_client_factory):
        """A1 model defaults to prot_p when no cache exists."""
        client = ftp_client_factory(printer_model="A1")
        assert client._should_use_prot_c() is False
        assert client.connect() is True
        client.disconnect()

    def test_a1_force_prot_c(self, ftp_client_factory):
        """A1 model with force_prot_c uses clear data channel."""
        client = ftp_client_factory(printer_model="A1", force_prot_c=True)
        assert client._should_use_prot_c() is True
        assert client.connect() is True
        client.disconnect()

    def test_cached_mode_respected(self, ftp_client_factory):
        """Cached mode is used on subsequent connections."""
        BambuFTPClient.cache_mode("127.0.0.1", "prot_c")
        client = ftp_client_factory(printer_model="A1")
        assert client._should_use_prot_c() is True
        assert client.connect() is True
        client.disconnect()


# ---------------------------------------------------------------------------
# TestDisconnectServerGone - isolated class because server.stop() calls
# close_all() which nukes all asyncore sockets globally.
# ---------------------------------------------------------------------------
class TestDisconnectServerGone:
    """Test disconnect behavior when the server has stopped."""

    def test_disconnect_after_server_gone(self, ftp_certs, tmp_path):
        """Disconnect after server has stopped does not raise.

        disconnect() catches OSError, ftplib.Error, and EOFError so that
        best-effort cleanup never propagates exceptions to the caller.
        """
        from backend.tests.unit.services.mock_ftp_server import (
            MockBambuFTPServer,
        )

        from .conftest import _find_free_port

        cert_path, key_path = ftp_certs
        port = _find_free_port()
        server = MockBambuFTPServer("127.0.0.1", port, str(tmp_path), cert_path, key_path)
        server.start()

        client = BambuFTPClient("127.0.0.1", "12345678", timeout=5.0)
        client.FTP_PORT = port
        client.connect()

        server.stop()
        # Should not raise - disconnect() catches all connection errors
        client.disconnect()
        assert client._ftp is None


# ---------------------------------------------------------------------------
# TestListFiles
# ---------------------------------------------------------------------------
class TestListFiles:
    """Tests for directory listing."""

    def test_list_empty_directory(self, ftp_client_factory):
        """Listing an empty directory returns empty list."""
        client = ftp_client_factory()
        client.connect()
        files = client.list_files("/cache")
        assert files == []
        client.disconnect()

    def test_list_directory_with_files(self, ftp_client_factory, ftp_server):
        """Files in directory are listed correctly."""
        ftp_server.add_file("cache/test.3mf", b"x" * 1024)
        ftp_server.add_file("cache/test2.gcode", b"y" * 512)
        client = ftp_client_factory()
        client.connect()
        files = client.list_files("/cache")
        names = {f["name"] for f in files}
        assert "test.3mf" in names
        assert "test2.gcode" in names
        client.disconnect()

    def test_directories_marked(self, ftp_client_factory, ftp_server):
        """Subdirectories are identified with is_directory=True."""
        ftp_server.add_directory("model/subdir")
        client = ftp_client_factory()
        client.connect()
        files = client.list_files("/model")
        dirs = [f for f in files if f["is_directory"]]
        assert len(dirs) >= 1
        assert dirs[0]["name"] == "subdir"
        client.disconnect()

    def test_nonexistent_path_returns_empty(self, ftp_client_factory):
        """Listing a nonexistent path returns empty list."""
        client = ftp_client_factory()
        client.connect()
        files = client.list_files("/nonexistent/path")
        assert files == []
        client.disconnect()

    def test_file_sizes_and_paths(self, ftp_client_factory, ftp_server):
        """File sizes and full paths are parsed correctly."""
        ftp_server.add_file("cache/sized.bin", b"a" * 2048)
        client = ftp_client_factory()
        client.connect()
        files = client.list_files("/cache")
        sized = [f for f in files if f["name"] == "sized.bin"]
        assert len(sized) == 1
        assert sized[0]["size"] == 2048
        assert sized[0]["path"] == "/cache/sized.bin"
        client.disconnect()


# ---------------------------------------------------------------------------
# TestDownload
# ---------------------------------------------------------------------------
class TestDownload:
    """Tests for file download operations."""

    def test_download_file_returns_bytes(self, ftp_client_factory, ftp_server):
        """download_file() returns file content as bytes."""
        content = b"Hello FTP World!"
        ftp_server.add_file("cache/hello.txt", content)
        client = ftp_client_factory()
        client.connect()
        result = client.download_file("/cache/hello.txt")
        assert result == content
        client.disconnect()

    def test_download_file_missing(self, ftp_client_factory):
        """download_file() returns None for missing file."""
        client = ftp_client_factory()
        client.connect()
        result = client.download_file("/cache/does_not_exist.txt")
        assert result is None
        client.disconnect()

    def test_download_to_file_writes_to_disk(self, ftp_client_factory, ftp_server, tmp_path):
        """download_to_file() writes content to local filesystem."""
        content = b"Downloaded content"
        ftp_server.add_file("cache/dl.bin", content)
        local = tmp_path / "output" / "dl.bin"
        client = ftp_client_factory()
        client.connect()
        result = client.download_to_file("/cache/dl.bin", local)
        assert result is True
        assert local.read_bytes() == content
        client.disconnect()

    def test_download_to_file_creates_parent_dirs(self, ftp_client_factory, ftp_server, tmp_path):
        """download_to_file() creates parent directories automatically."""
        ftp_server.add_file("cache/nested.txt", b"nested content")
        local = tmp_path / "deep" / "nested" / "path" / "nested.txt"
        client = ftp_client_factory()
        client.connect()
        result = client.download_to_file("/cache/nested.txt", local)
        assert result is True
        assert local.exists()
        client.disconnect()

    def test_a_short_download_is_refused(self, ftp_client_factory, ftp_server, tmp_path):
        """Fewer bytes than the printer says the file holds is a failed download,
        not a file: a truncated 3MF attached to an archive fails later, far from
        the cause (upstream 55cc64c8). The partial copy is removed."""
        ftp_server.add_file("cache/short.3mf", b"only part of it")
        local = tmp_path / "short.3mf"
        client = ftp_client_factory()
        client.connect()
        client._ftp.size = lambda path: 4096
        assert client.download_to_file("/cache/short.3mf", local) is False
        assert not local.exists()
        client.disconnect()

    def test_a_download_the_printer_cannot_size_is_kept(self, ftp_client_factory, ftp_server, tmp_path):
        """No SIZE answer is no evidence either way — the download stands as before."""
        import ftplib

        content = b"whole file"
        ftp_server.add_file("cache/nosize.3mf", content)
        local = tmp_path / "nosize.3mf"
        client = ftp_client_factory()
        client.connect()
        client._ftp.size = lambda path: (_ for _ in ()).throw(ftplib.error_perm("502 SIZE not implemented."))
        assert client.download_to_file("/cache/nosize.3mf", local) is True
        assert local.read_bytes() == content
        client.disconnect()

    def test_zero_byte_download_returns_false(self, ftp_client_factory, ftp_server, tmp_path):
        """0-byte download returns False and cleans up (regression test)."""
        ftp_server.add_file("cache/empty.bin", b"")
        local = tmp_path / "empty.bin"
        client = ftp_client_factory()
        client.connect()
        result = client.download_to_file("/cache/empty.bin", local)
        assert result is False
        assert not local.exists()
        client.disconnect()

    def test_download_to_file_missing_raises_not_on_printer(self, ftp_client_factory, tmp_path):
        """Missing file raises FileNotOnPrinterError so callers can short-circuit
        the retry loop — 550 means the file isn't there and retrying won't help."""
        local = tmp_path / "missing.bin"
        client = ftp_client_factory()
        client.connect()
        try:
            with pytest.raises(FileNotOnPrinterError):
                client.download_to_file("/cache/no_such_file.bin", local)
        finally:
            client.disconnect()

    def test_download_large_file(self, ftp_client_factory, ftp_server):
        """Large file download (>1MB) works correctly."""
        large_content = b"X" * (1024 * 1024 + 500)  # ~1MB + 500 bytes
        ftp_server.add_file("cache/large.bin", large_content)
        client = ftp_client_factory()
        client.connect()
        result = client.download_file("/cache/large.bin")
        assert result == large_content
        client.disconnect()

    def test_download_not_connected(self):
        """download_file() returns None when not connected."""
        client = BambuFTPClient("127.0.0.1", "12345678")
        assert client.download_file("/cache/test.bin") is None


# ---------------------------------------------------------------------------
# TestUpload
# ---------------------------------------------------------------------------
class TestUpload:
    """Tests for file upload operations."""

    def test_upload_success(self, ftp_client_factory, ftp_server, tmp_path):
        """Successful upload via transfercmd (not storbinary)."""
        content = b"Upload test content"
        local = tmp_path / "upload.3mf"
        local.write_bytes(content)
        client = ftp_client_factory()
        client.connect()
        result = client.upload_file(local, "/cache/upload.3mf")
        assert result is True
        client.disconnect()
        _wait_for_server_file(ftp_server, "cache/upload.3mf", content)
        client2 = ftp_client_factory()
        client2.connect()
        downloaded = client2.download_file("/cache/upload.3mf")
        assert downloaded == content
        client2.disconnect()

    def test_upload_is_binary(self, ftp_client_factory, ftp_server, tmp_path):
        """CR LF and lone CR / LF bytes arrive unchanged (upstream #3853).

        Without TYPE I the manual STOR runs in the FTP default type, ASCII, and an RFC 959 server (pyftpdlib
        here) rewrites line endings: a 3MF (zip) loses bytes and no longer opens.
        """
        content = b"PK\x03\x04" + bytes(range(256)) + b"\r\n" * 64 + b"\n\r" * 64 + b"\r" + b"\n"
        local = tmp_path / "binary.3mf"
        local.write_bytes(content)
        client = ftp_client_factory()
        client.connect()
        assert client.upload_file(local, "/cache/binary.3mf") is True
        client.disconnect()
        _wait_for_server_file(ftp_server, "cache/binary.3mf", content)
        client2 = ftp_client_factory()
        client2.connect()
        assert client2.download_file("/cache/binary.3mf") == content
        client2.disconnect()

    def test_upload_is_binary_after_listing(self, ftp_client_factory, ftp_server, tmp_path):
        """A LIST earlier on the same session leaves TYPE A; the upload is still binary (upstream #3853)."""
        content = b"PK\x03\x04" + b"\r\n" * 32 + bytes(range(256))
        local = tmp_path / "after_list.3mf"
        local.write_bytes(content)
        client = ftp_client_factory()
        client.connect()
        client.list_files("/cache")
        assert client.upload_file(local, "/cache/after_list.3mf") is True
        client.disconnect()
        _wait_for_server_file(ftp_server, "cache/after_list.3mf", content)
        client2 = ftp_client_factory()
        client2.connect()
        assert client2.download_file("/cache/after_list.3mf") == content
        client2.disconnect()

    def test_upload_bytes_is_binary_after_listing(self, ftp_client_factory, ftp_server):
        """``upload_bytes`` is a manual STOR too, and asks for binary mode the same way (upstream #3853)."""
        data = b"PK\x03\x04" + b"\r\n" * 32 + b"\n\r" * 8 + bytes(range(256))
        client = ftp_client_factory()
        client.connect()
        client.list_files("/cache")
        assert client.upload_bytes(data, "/cache/bytes_after_list.bin") is True
        client.disconnect()
        _wait_for_server_file(ftp_server, "cache/bytes_after_list.bin", data)
        client2 = ftp_client_factory()
        client2.connect()
        assert client2.download_file("/cache/bytes_after_list.bin") == data
        client2.disconnect()

    def test_upload_progress_callback(self, ftp_client_factory, ftp_server, tmp_path):
        """Progress callback receives updates during upload."""
        content = b"P" * 2048
        local = tmp_path / "progress.bin"
        local.write_bytes(content)

        progress_calls = []

        def on_progress(uploaded, total):
            progress_calls.append((uploaded, total))

        client = ftp_client_factory()
        client.connect()
        client.upload_file(local, "/cache/progress.bin", on_progress)
        assert len(progress_calls) >= 1
        # Last call should report full file uploaded
        assert progress_calls[-1][0] == len(content)
        assert progress_calls[-1][1] == len(content)
        client.disconnect()

    def test_upload_not_connected(self, tmp_path):
        """Upload when not connected returns False."""
        local = tmp_path / "test.bin"
        local.write_bytes(b"data")
        client = BambuFTPClient("127.0.0.1", "12345678")
        assert client.upload_file(local, "/cache/test.bin") is False

    def test_upload_553_no_sd_card(self, ftp_client_factory, ftp_server, tmp_path):
        """553 error (no SD card) returns False."""
        ftp_server.inject_failure("STOR", 553, "Could not create file.")
        local = tmp_path / "test.bin"
        local.write_bytes(b"data")
        client = ftp_client_factory()
        client.connect()
        result = client.upload_file(local, "/cache/test.bin")
        assert result is False
        client.disconnect()

    def test_upload_550_permission_denied(self, ftp_client_factory, ftp_server, tmp_path):
        """550 error (permission denied) returns False."""
        ftp_server.inject_failure("STOR", 550, "Permission denied.")
        local = tmp_path / "test.bin"
        local.write_bytes(b"data")
        client = ftp_client_factory()
        client.connect()
        result = client.upload_file(local, "/cache/test.bin")
        assert result is False
        client.disconnect()

    def test_upload_552_storage_full(self, ftp_client_factory, ftp_server, tmp_path):
        """552 error (storage full) returns False."""
        ftp_server.inject_failure("STOR", 552, "Storage quota exceeded.")
        local = tmp_path / "test.bin"
        local.write_bytes(b"data")
        client = ftp_client_factory()
        client.connect()
        result = client.upload_file(local, "/cache/test.bin")
        assert result is False
        client.disconnect()

    def test_upload_bytes_success(self, ftp_client_factory, ftp_server):
        """upload_bytes() writes data to server."""
        data = b"Bytes upload content"
        client = ftp_client_factory()
        client.connect()
        result = client.upload_bytes(data, "/cache/bytes.bin")
        assert result is True
        client.disconnect()
        # Verify via fresh connection (poll with backoff - see upload_file test)
        _wait_for_server_file(ftp_server, "cache/bytes.bin", data)
        client2 = ftp_client_factory()
        client2.connect()
        downloaded = client2.download_file("/cache/bytes.bin")
        assert downloaded == data
        client2.disconnect()

    def test_upload_bytes_failure(self, ftp_client_factory, ftp_server):
        """upload_bytes() returns False on STOR failure."""
        ftp_server.inject_failure("STOR", 553, "No space.")
        client = ftp_client_factory()
        client.connect()
        result = client.upload_bytes(b"data", "/cache/fail.bin")
        assert result is False
        client.disconnect()

    def test_upload_large_chunked(self, ftp_client_factory, ftp_server, tmp_path):
        """Large file upload in chunks completes without error.

        Uses 2.5MB to trigger multiple chunks with 64KB CHUNK_SIZE.
        Content verification skipped because upload_file() skips
        voidresp() for all models, so the server may still be flushing
        when we check. The upload result=True confirms the client sent
        all chunks without error.
        """
        content = b"C" * (1024 * 1024 * 2 + 512 * 1024)
        local = tmp_path / "large.bin"
        local.write_bytes(content)

        progress_calls = []

        def on_progress(uploaded, total):
            progress_calls.append((uploaded, total))

        client = ftp_client_factory()
        client.connect()
        result = client.upload_file(local, "/cache/large.bin", on_progress)
        assert result is True
        # Verify many chunks were sent (2.5MB / 64KB = 40 chunks)
        assert len(progress_calls) >= 38
        assert progress_calls[-1][0] == len(content)
        client.disconnect()


# ---------------------------------------------------------------------------
# B.5 / upstream Bambuddy #1417 + #1417-followup — voidresp ftplib.Error
#
# Some printer firmware revisions (notably P2S) emit a 426 "Failure reading
# network stream" on the FTP control channel after a successful data
# transfer, because the TLS data-channel close races the 226 confirmation.
# The old broad "except Exception: warn and proceed" swallowed this — so
# BamDude sent the print command, the printer surfaced "unable to parse
# 3MF" 30s later, and the user saw nothing in the logs to suggest the upload
# had failed (#1417). Naively tightening to re-raise on ftplib.Error broke
# the legitimate case where the file is actually on the SD card and the 426
# is just protocol noise (#1417-followup, same hardware confirmed working
# after clean SD-card check). The current behaviour disambiguates via an
# FTP SIZE probe: match → noise (proceed with warning); mismatch / probe
# fails → real truncation (return False, no print command).
# ---------------------------------------------------------------------------
class TestVoidrespErrorTransientVsTruncated:
    """Pin the 426 / ftplib.Error → SIZE-disambiguated behaviour."""

    def _make_426(self):
        import ftplib

        return ftplib.error_temp("426 Failure reading network stream.")

    def _client_426(self, ftp_client_factory, server_size: int):
        """A connected client whose STOR ends in a 426 and whose SIZE answers
        ``server_size`` — one per upload, since a 426 leaves the session
        mid-reply."""
        client = ftp_client_factory()
        client.connect()
        client._ftp.voidresp = lambda: (_ for _ in ()).throw(self._make_426())
        client._ftp.size = lambda path: server_size
        return client

    def test_upload_file_intact_treats_426_as_transient(self, ftp_client_factory, ftp_server, tmp_path):
        """SIZE matches → 426 is noise from TLS race; upload_file returns True.

        pyftpdlib only flushes to disk on a clean voidresp, so we inject a
        SIZE return matching the buffer length directly — that's exactly
        what the printer would report once the file is actually on disk.
        """
        content = b"intact-content"
        local = tmp_path / "intact.3mf"
        local.write_bytes(content)
        client = ftp_client_factory()
        client.connect()
        # Patch voidresp to raise 426 and size() to return the matching size.
        client._ftp.voidresp = lambda: (_ for _ in ()).throw(self._make_426())
        client._ftp.size = lambda path: len(content)  # matches local size
        result = client.upload_file(local, "/cache/intact.3mf")
        assert result is True
        client.disconnect()

    def test_upload_file_truncated_returns_false_on_426(self, ftp_client_factory, ftp_server, tmp_path):
        """SIZE mismatches local size → real truncation; upload_file returns False."""
        content = b"truncated-content-is-much-longer-than-what-disk-has"
        local = tmp_path / "truncated.3mf"
        local.write_bytes(content)
        client = ftp_client_factory()
        client.connect()
        client._ftp.voidresp = lambda: (_ for _ in ()).throw(self._make_426())
        client._ftp.size = lambda path: 3  # much smaller than len(content)
        result = client.upload_file(local, "/cache/truncated.3mf")
        assert result is False
        client.disconnect()

    def test_upload_file_returns_false_when_size_check_fails(self, ftp_client_factory, ftp_server, tmp_path):
        """If even the SIZE probe raises, we can't confirm intact → fail closed."""
        import ftplib

        content = b"probe-fails"
        local = tmp_path / "probe.3mf"
        local.write_bytes(content)
        client = ftp_client_factory()
        client.connect()
        client._ftp.voidresp = lambda: (_ for _ in ()).throw(self._make_426())
        client._ftp.size = lambda path: (_ for _ in ()).throw(ftplib.error_perm("550 Not found."))
        result = client.upload_file(local, "/cache/probe.3mf")
        assert result is False
        client.disconnect()

    def test_upload_bytes_intact_treats_426_as_transient(self, ftp_client_factory, ftp_server):
        """upload_bytes mirrors upload_file: SIZE matches → True."""
        data = b"intact-bytes"
        client = ftp_client_factory()
        client.connect()
        client._ftp.voidresp = lambda: (_ for _ in ()).throw(self._make_426())
        client._ftp.size = lambda path: len(data)
        result = client.upload_bytes(data, "/cache/intact_bytes.bin")
        assert result is True
        client.disconnect()

    def test_upload_bytes_truncated_returns_false(self, ftp_client_factory, ftp_server):
        data = b"the-real-content-is-this-long"
        client = ftp_client_factory()
        client.connect()
        client._ftp.voidresp = lambda: (_ for _ in ()).throw(self._make_426())
        client._ftp.size = lambda path: 4
        result = client.upload_bytes(data, "/cache/truncated_bytes.bin")
        assert result is False
        client.disconnect()

    def test_verified_426_logs_at_info_not_warning(self, ftp_client_factory, ftp_server, tmp_path, caplog):
        """A 426 whose bytes the SIZE probe verified is how Bambu FTPS
        normally ends a transfer, not a fault, so it must not be a WARNING
        (upstream #2987: 54 of them in one support bundle, every one followed
        by a completed upload, burying the handshake failures that actually
        cost prints). Both upload paths."""
        import logging

        content = b"data" * 256
        local = tmp_path / "intact.3mf"
        local.write_bytes(content)
        with caplog.at_level(logging.INFO, logger="backend.app.services.bambu_ftp"):
            client = self._client_426(ftp_client_factory, len(content))
            assert client.upload_file(local, "/cache/intact.3mf") is True
            client.disconnect()
            client = self._client_426(ftp_client_factory, len(content))
            assert client.upload_bytes(content, "/cache/intact_bytes.bin") is True
            client.disconnect()

        intact = [r for r in caplog.records if "file intact" in r.getMessage()]
        assert len(intact) == 2, "the proceed path must still say why it proceeded"
        assert [r.levelno for r in intact] == [logging.INFO, logging.INFO]

    def test_unverified_426_still_logs_an_error(self, ftp_client_factory, ftp_server, tmp_path, caplog):
        """The half that must stay loud: bytes that did not verify."""
        import logging

        content = b"data" * 256
        local = tmp_path / "truncated.3mf"
        local.write_bytes(content)
        with caplog.at_level(logging.INFO, logger="backend.app.services.bambu_ftp"):
            client = self._client_426(ftp_client_factory, 100)
            assert client.upload_file(local, "/cache/truncated.3mf") is False
            client.disconnect()
            client = self._client_426(ftp_client_factory, 100)
            assert client.upload_bytes(content, "/cache/truncated_bytes.bin") is False
            client.disconnect()

        rejected = [r for r in caplog.records if "rejected by printer" in r.getMessage()]
        assert len(rejected) == 2
        assert all(r.levelno == logging.ERROR for r in rejected)


# ---------------------------------------------------------------------------
# TestDelete
# ---------------------------------------------------------------------------
class TestDelete:
    """Tests for file deletion."""

    def test_delete_success(self, ftp_client_factory, ftp_server):
        """Successful file deletion."""
        from backend.app.services.bambu_ftp import DeleteResult

        ftp_server.add_file("cache/to_delete.bin", b"delete me")
        client = ftp_client_factory()
        client.connect()
        result = client.delete_file("/cache/to_delete.bin")
        assert result == DeleteResult.DELETED
        assert not ftp_server.file_exists("cache/to_delete.bin")
        client.disconnect()

    def test_delete_not_found(self, ftp_client_factory):
        """Deleting a nonexistent file returns NOT_FOUND (550, #1721)."""
        from backend.app.services.bambu_ftp import DeleteResult

        client = ftp_client_factory()
        client.connect()
        result = client.delete_file("/cache/no_such_file.bin")
        assert result == DeleteResult.NOT_FOUND
        client.disconnect()

    def test_delete_not_connected(self):
        """Delete when not connected returns FAILED."""
        from backend.app.services.bambu_ftp import DeleteResult

        client = BambuFTPClient("127.0.0.1", "12345678")
        assert client.delete_file("/cache/test.bin") == DeleteResult.FAILED


# ---------------------------------------------------------------------------
# TestFileSize
# ---------------------------------------------------------------------------
class TestFileSize:
    """Tests for get_file_size."""

    def test_file_size_correct(self, ftp_client_factory, ftp_server):
        """Returns correct file size."""
        ftp_server.add_file("cache/sized.bin", b"a" * 4096)
        client = ftp_client_factory()
        client.connect()
        size = client.get_file_size("/cache/sized.bin")
        assert size == 4096
        client.disconnect()

    def test_file_size_missing(self, ftp_client_factory):
        """Returns None for missing file."""
        client = ftp_client_factory()
        client.connect()
        size = client.get_file_size("/cache/no_file.bin")
        assert size is None
        client.disconnect()

    def test_file_size_not_connected(self):
        """Returns None when not connected."""
        client = BambuFTPClient("127.0.0.1", "12345678")
        assert client.get_file_size("/cache/test.bin") is None


# ---------------------------------------------------------------------------
# TestStorageInfo
# ---------------------------------------------------------------------------
class TestStorageInfo:
    """Tests for storage info and diagnostics."""

    def test_avbl_parsed(self, ftp_client_factory, ftp_server):
        """AVBL response is parsed for free_bytes."""
        ftp_server.set_avbl_bytes(5000000000)
        client = ftp_client_factory()
        client.connect()
        info = client.get_storage_info()
        assert info is not None
        assert info["free_bytes"] == 5000000000
        client.disconnect()

    def test_used_bytes_from_scan(self, ftp_client_factory, ftp_server):
        """used_bytes calculated from directory scan."""
        ftp_server.add_file("cache/file1.bin", b"a" * 1000)
        ftp_server.add_file("cache/file2.bin", b"b" * 2000)
        client = ftp_client_factory()
        client.connect()
        info = client.get_storage_info()
        assert info is not None
        assert info["used_bytes"] >= 3000  # At least these two files
        client.disconnect()

    def test_storage_info_not_connected(self):
        """Returns None when not connected."""
        client = BambuFTPClient("127.0.0.1", "12345678")
        assert client.get_storage_info() is None

    def test_diagnose_storage_success(self, ftp_client_factory, ftp_server):
        """diagnose_storage() returns connected=True with working diagnostics."""
        client = ftp_client_factory()
        client.connect()
        diag = client.diagnose_storage()
        assert diag["connected"] is True
        assert diag["can_list_root"] is True
        assert diag["can_list_cache"] is True
        assert diag["pwd"] is not None
        assert diag["storage_info"] is not None
        client.disconnect()

    def test_diagnose_storage_not_connected(self):
        """diagnose_storage() reports not connected."""
        client = BambuFTPClient("127.0.0.1", "12345678")
        diag = client.diagnose_storage()
        assert diag["connected"] is False
        assert "FTP not connected" in diag["errors"]


# ---------------------------------------------------------------------------
# TestModelSpecificBehavior
# ---------------------------------------------------------------------------
class TestModelSpecificBehavior:
    """Tests for printer model-specific FTP behavior."""

    def test_x1c_upload(self, ftp_client_factory, ftp_server, tmp_path):
        """X1C upload with session reuse succeeds."""
        content = b"X1C upload data"
        local = tmp_path / "x1c.3mf"
        local.write_bytes(content)
        client = ftp_client_factory(printer_model="X1C")
        client.connect()
        result = client.upload_file(local, "/cache/x1c.3mf")
        assert result is True
        client.disconnect()
        # Verify via fresh connection
        time.sleep(_UPLOAD_FLUSH_DELAY)
        client2 = ftp_client_factory(printer_model="X1C")
        client2.connect()
        downloaded = client2.download_file("/cache/x1c.3mf")
        assert downloaded == content
        client2.disconnect()

    def test_a1_upload_prot_c(self, ftp_client_factory, ftp_server, tmp_path):
        """A1 model upload with prot_c succeeds."""
        content = b"A1 upload data"
        local = tmp_path / "a1.3mf"
        local.write_bytes(content)
        client = ftp_client_factory(printer_model="A1", force_prot_c=True)
        client.connect()
        result = client.upload_file(local, "/cache/a1.3mf")
        assert result is True
        client.disconnect()
        # Verify via fresh connection
        time.sleep(_UPLOAD_FLUSH_DELAY)
        client2 = ftp_client_factory(printer_model="A1", force_prot_c=True)
        client2.connect()
        downloaded = client2.download_file("/cache/a1.3mf")
        assert downloaded == content
        client2.disconnect()

    def test_a1_mini_upload(self, ftp_client_factory, ftp_server, tmp_path):
        """A1 Mini model upload succeeds."""
        content = b"A1 Mini data"
        local = tmp_path / "a1mini.3mf"
        local.write_bytes(content)
        client = ftp_client_factory(printer_model="A1 Mini", force_prot_c=True)
        client.connect()
        result = client.upload_file(local, "/cache/a1mini.3mf")
        assert result is True
        client.disconnect()

    def test_p1s_upload(self, ftp_client_factory, ftp_server, tmp_path):
        """P1S model upload with session reuse succeeds."""
        content = b"P1S upload data"
        local = tmp_path / "p1s.3mf"
        local.write_bytes(content)
        client = ftp_client_factory(printer_model="P1S")
        client.connect()
        result = client.upload_file(local, "/cache/p1s.3mf")
        assert result is True
        client.disconnect()

    def test_unknown_model_defaults_prot_p(self, ftp_client_factory):
        """Unknown model defaults to prot_p."""
        client = ftp_client_factory(printer_model="FuturePrinter3000")
        assert client._is_a1_model() is False
        assert client._should_use_prot_c() is False
        assert client.connect() is True
        client.disconnect()

    def test_mode_cache_persists_and_clears(self, ftp_client_factory):
        """Mode cache works within a test and clears between tests."""
        # Cache should be empty at start (autouse fixture clears it)
        assert BambuFTPClient._mode_cache == {}

        # Connect and cache a mode
        BambuFTPClient.cache_mode("127.0.0.1", "prot_p")
        assert BambuFTPClient._mode_cache["127.0.0.1"] == "prot_p"

        # New client for same IP uses cached mode
        client = ftp_client_factory(printer_model="A1")
        assert client._get_cached_mode() == "prot_p"
        assert client._should_use_prot_c() is False
        client.disconnect()


# ---------------------------------------------------------------------------
# TestAsyncWrappers
# ---------------------------------------------------------------------------
class TestAsyncWrappers:
    """Tests for async wrapper functions using patch_ftp_port fixture."""

    @pytest.mark.asyncio
    async def test_upload_file_async_success(self, patch_ftp_port, tmp_path):
        """upload_file_async succeeds for X1C."""
        content = b"async upload"
        local = tmp_path / "async_up.3mf"
        local.write_bytes(content)
        result = await upload_file_async(
            "127.0.0.1",
            "12345678",
            local,
            "/cache/async_up.3mf",
            timeout=30.0,
            printer_model="X1C",
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_upload_file_async_a1_fallback(self, patch_ftp_port, tmp_path):
        """upload_file_async tries prot_p then falls back to prot_c for A1."""
        content = b"a1 async upload"
        local = tmp_path / "a1_async.3mf"
        local.write_bytes(content)
        # For A1 models, if prot_p succeeds we get True.
        # If prot_p fails, it tries prot_c. Either way should succeed
        # against our mock server which accepts both.
        result = await upload_file_async(
            "127.0.0.1",
            "12345678",
            local,
            "/cache/a1_async.3mf",
            timeout=30.0,
            printer_model="A1",
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_a1_upload_reopens_ftps_to_verify_after_a_lost_reply(
        self, patch_ftp_port, ftp_server, tmp_path, monkeypatch
    ):
        source = tmp_path / "unconfirmed.3mf"
        content = b"complete upload data"
        source.write_bytes(content)
        sessions = []
        connect = BambuFTPClient.connect

        def connect_injecting_lost_reply(client):
            if sessions:
                assert sessions[-1].sock is None
            if not connect(client):
                return False
            sessions.append(client._ftp)
            if len(sessions) == 1:

                def lose_reply():
                    raise TimeoutError("simulated lost STOR reply")

                monkeypatch.setattr(client._ftp, "voidresp", lose_reply)
            return True

        monkeypatch.setattr(BambuFTPClient, "connect", connect_injecting_lost_reply)
        monkeypatch.setattr(BambuFTPClient, "_mode_cache", {})
        assert await upload_file_async(
            "127.0.0.1",
            "12345678",
            source,
            "/cache/unconfirmed.3mf",
            timeout=30.0,
            printer_model="A1",
        )
        old, fresh = sessions
        assert old is not fresh
        assert ftp_server.read_file("cache/unconfirmed.3mf") == content

    @pytest.mark.asyncio
    async def test_upload_file_async_timeout_salvages_completed_zombie(self, tmp_path, monkeypatch):
        """A slow upload must not be retried on top of itself (#2529).

        ``asyncio.wait_for`` cannot cancel a ``run_in_executor`` thread, so the
        STOR keeps going after we stop waiting. Returning False immediately let
        ``with_ftp_retry`` start attempt 2 while attempt 1's thread was still
        uploading — and ``_ftp_serialized`` deliberately releases its per-IP lock
        between attempts, so the second session hit an FTPS server that accepts
        about one, got answered in plaintext and failed with
        WRONG_VERSION_NUMBER. Both attempts then failed on an upload that was
        merely slow.

        Same salvage shape the download path has had since #972 / #1014.
        """
        from backend.app.services import bambu_ftp

        bambu_ftp.BambuFTPClient._mode_cache.pop("127.0.0.1", None)

        local = tmp_path / "slow.3mf"
        local.write_bytes(b"slow but complete")

        class FakeClient:
            """Connects instantly; upload_file sleeps past wait_for's timeout,
            then reports success."""

            def __init__(self, *args, **kwargs):
                pass

            def connect(self):
                return True

            def upload_file(self, local_path, remote_path, progress_callback=None, *, checkpoint=None):
                time.sleep(0.4)  # longer than wait_for timeout=0.1
                return True

            def disconnect(self):
                pass

        monkeypatch.setattr(bambu_ftp, "BambuFTPClient", FakeClient)
        monkeypatch.setattr(FakeClient, "_mode_cache", {}, raising=False)
        monkeypatch.setattr(FakeClient, "A1_MODELS", {"A1"}, raising=False)
        monkeypatch.setattr(FakeClient, "cache_mode", staticmethod(lambda ip, mode: None), raising=False)

        result = await upload_file_async(
            "127.0.0.1",
            "12345678",
            local,
            "/cache/slow.3mf",
            timeout=0.1,
            printer_model="X1C",
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_upload_file_async_timeout_no_salvage_when_incomplete(self, tmp_path, monkeypatch):
        """A genuinely stuck upload still reports failure — the grace window
        salvages a *completed* thread, it doesn't paper over a dead one."""
        from backend.app.services import bambu_ftp

        bambu_ftp.BambuFTPClient._mode_cache.pop("127.0.0.1", None)

        local = tmp_path / "stuck.3mf"
        local.write_bytes(b"never lands")

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def connect(self):
                return True

            def upload_file(self, local_path, remote_path, progress_callback=None, *, checkpoint=None):
                time.sleep(0.3)
                return False  # never signals success

            def disconnect(self):
                pass

        monkeypatch.setattr(bambu_ftp, "BambuFTPClient", FakeClient)
        monkeypatch.setattr(FakeClient, "_mode_cache", {}, raising=False)
        monkeypatch.setattr(FakeClient, "A1_MODELS", {"A1"}, raising=False)
        monkeypatch.setattr(FakeClient, "cache_mode", staticmethod(lambda ip, mode: None), raising=False)

        result = await upload_file_async(
            "127.0.0.1",
            "12345678",
            local,
            "/cache/stuck.3mf",
            timeout=0.1,
            printer_model="X1C",
        )
        assert result is False

    def test_upload_deadline_follows_the_file_size(self, tmp_path):
        """A flat 600 s cut every big file on a slow link (upstream #2529): an X2D
        firmware image of 780 MB over FTPS was abandoned and restarted from zero
        four times. The deadline grows with the file at the floor rate."""
        from backend.app.services import bambu_ftp

        small = tmp_path / "small.3mf"
        small.write_bytes(b"x" * 1024)
        assert bambu_ftp._upload_deadline(small) == bambu_ftp._UPLOAD_MIN_TIMEOUT
        assert bambu_ftp._upload_deadline(tmp_path / "missing.zip") == bambu_ftp._UPLOAD_MIN_TIMEOUT

        firmware = tmp_path / "offline-ota-x2d.zip"
        with open(firmware, "wb") as f:
            f.truncate(779_813_802)
        deadline = bambu_ftp._upload_deadline(str(firmware))
        assert deadline == 779_813_802 / bambu_ftp._UPLOAD_FLOOR_BYTES_PER_SEC
        assert deadline > 8 * 3600

    @staticmethod
    def _stuck_client(monkeypatch, made: list):
        """A client whose upload outlives any test deadline and its grace, then fails."""
        from backend.app.services import bambu_ftp

        class FakeClient:
            failure = None

            def __init__(self, *args, **kwargs):
                made.append(kwargs.get("force_prot_c"))

            def connect(self):
                return True

            def upload_file(self, local_path, remote_path, progress_callback=None, *, checkpoint=None):
                time.sleep(1.0)
                return False

            def disconnect(self):
                pass

        monkeypatch.setattr(bambu_ftp, "BambuFTPClient", FakeClient)
        monkeypatch.setattr(FakeClient, "_mode_cache", {}, raising=False)
        monkeypatch.setattr(FakeClient, "A1_MODELS", {"A1"}, raising=False)
        monkeypatch.setattr(FakeClient, "cache_mode", staticmethod(lambda ip, mode: None), raising=False)

    @pytest.mark.asyncio
    async def test_upload_without_a_timeout_takes_the_size_deadline(self, tmp_path, monkeypatch):
        """No caller passes ``timeout``: the deadline comes from the file, and its overrun
        is reported as ``stalled`` with that deadline."""
        from backend.app.services import bambu_ftp

        made: list = []
        self._stuck_client(monkeypatch, made)
        monkeypatch.setattr(bambu_ftp, "_upload_deadline", lambda path: 0.1)
        local = tmp_path / "slow.zip"
        local.write_bytes(b"firmware")
        report = bambu_ftp.UploadReport()

        result = await upload_file_async(
            "127.0.0.1", "12345678", local, "/slow.zip", printer_model="X2D", report=report
        )

        assert result is False
        assert report.failure is not None and report.failure.kind == "stalled"
        assert "0s deadline" in report.failure.detail

    @pytest.mark.asyncio
    async def test_an_overrun_deadline_is_not_retried(self, tmp_path, monkeypatch):
        """Neither ``with_ftp_retry`` nor the A1 prot_c fallback starts the transfer again:
        the link stayed below the floor rate for the whole deadline (upstream #2529)."""
        from backend.app.services import bambu_ftp

        made: list = []
        self._stuck_client(monkeypatch, made)
        local = tmp_path / "slow.3mf"
        local.write_bytes(b"model")
        report = bambu_ftp.UploadReport()

        result = await bambu_ftp.with_ftp_retry(
            upload_file_async,
            "127.0.0.1",
            "12345678",
            local,
            "/slow.3mf",
            timeout=0.1,
            printer_model="A1",
            report=report,
            max_retries=3,
            retry_delay=0.01,
        )

        assert result is None
        assert made == [False], "one prot_p attempt, no prot_c fallback, no retry"
        assert report.failure.kind == "stalled"

    @pytest.mark.asyncio
    async def test_other_upload_failures_are_still_retried(self):
        from backend.app.services import bambu_ftp

        attempts = []
        report = bambu_ftp.UploadReport()

        async def upload_fails(*, report):
            attempts.append(1)
            report.failure = bambu_ftp.FtpFailure("transfer", "connection dropped")
            return False

        assert await bambu_ftp.with_ftp_retry(upload_fails, report=report, max_retries=2, retry_delay=0.01) is None
        assert len(attempts) == 3

    @pytest.mark.asyncio
    async def test_download_file_async_success(self, patch_ftp_port, tmp_path):
        """download_file_async succeeds."""
        server = patch_ftp_port
        content = b"async download content"
        server.add_file("cache/async_dl.bin", content)
        local = tmp_path / "async_dl.bin"
        result = await download_file_async(
            "127.0.0.1",
            "12345678",
            "/cache/async_dl.bin",
            local,
            timeout=30.0,
            printer_model="X1C",
        )
        assert result is True
        assert local.read_bytes() == content

    @pytest.mark.asyncio
    async def test_download_file_async_a1_fallback(self, patch_ftp_port, tmp_path):
        """download_file_async falls back for A1 models."""
        server = patch_ftp_port
        server.add_file("cache/a1_dl.bin", b"a1 data")
        local = tmp_path / "a1_dl.bin"
        result = await download_file_async(
            "127.0.0.1",
            "12345678",
            "/cache/a1_dl.bin",
            local,
            timeout=30.0,
            printer_model="A1",
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_a_download_slower_than_the_timeout_still_completes(self, tmp_path, monkeypatch):
        """⚠️ The timeout bounds the wait for a worker SLOT, not the transfer.

        It used to bound both, which made ``ftp_timeout`` a ceiling on file
        size rather than a stall detector: measured against a real P1S, a
        21.6 MB 3MF takes 96 s at 231 KB/s and could never finish inside the
        30 s default, so the print was archived with "no 3MF available". A
        stall is still caught — by the socket timeout on each recv, which is
        what a stall actually looks like. BambuStudio splits it the same way
        (`Http.cpp`: CONNECTTIMEOUT 10, TIMEOUT 0 = never).
        """
        from backend.app.services import bambu_ftp

        bambu_ftp.BambuFTPClient._mode_cache.pop("127.0.0.1", None)
        local = tmp_path / "slow.bin"
        expected = b"arrived long after the old deadline"

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def connect(self):
                return True

            def download_to_file(self, remote_path, local_path):
                time.sleep(1.0)  # 10x the caller's timeout
                local_path.write_bytes(expected)
                return True

            def disconnect(self):
                pass

        monkeypatch.setattr(bambu_ftp, "BambuFTPClient", FakeClient)
        monkeypatch.setattr(FakeClient, "_mode_cache", {}, raising=False)
        monkeypatch.setattr(FakeClient, "A1_MODELS", set(), raising=False)
        monkeypatch.setattr(FakeClient, "cache_mode", staticmethod(lambda ip, mode: None), raising=False)

        result = await download_file_async(
            "127.0.0.1", "12345678", "/cache/slow.bin", local, timeout=0.1, printer_model="X1C"
        )

        assert result is True
        assert local.read_bytes() == expected

    @pytest.mark.asyncio
    async def test_a_worker_slot_that_never_comes_is_still_bounded(self, tmp_path, monkeypatch):
        """⚠️ What the cap is actually for (#2572).

        On a farm where offline printers keep every executor thread busy on
        dead connects, a caller holding a DB connection would wait for a slot
        forever and pin the pool. That wait stays bounded; only the transfer
        was freed.
        """
        import asyncio

        from backend.app.services import bambu_ftp
        from backend.app.services.printer_file_lanes import ftp_key, printer_file_runtime

        bambu_ftp.BambuFTPClient._mode_cache.pop("127.0.0.1", None)
        local = tmp_path / "never.bin"
        connects: list[str] = []

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def connect(self):
                connects.append("connect")
                return True

            def download_to_file(self, remote_path, local_path):
                return True

            def disconnect(self):
                pass

        monkeypatch.setattr(bambu_ftp, "BambuFTPClient", FakeClient)
        monkeypatch.setattr(FakeClient, "_mode_cache", {}, raising=False)
        monkeypatch.setattr(FakeClient, "A1_MODELS", set(), raising=False)

        # Another operation holds the printer's lane and never lets go. The
        # admission wait is an asyncio wait on the loop with the caller's cap
        # (G10 U0: the old ``started.wait`` cap queued on the same executor
        # behind the very job it waited for, so it never fired).
        release = asyncio.Event()
        held = asyncio.Event()

        async def holder():
            async with printer_file_runtime.hold(ftp_key("127.0.0.1")):
                held.set()
                await release.wait()

        owner = asyncio.create_task(holder())
        await held.wait()
        try:
            started = time.monotonic()
            result = await download_file_async(
                "127.0.0.1", "12345678", "/cache/never.bin", local, timeout=0.1, printer_model="X1C"
            )
            elapsed = time.monotonic() - started
        finally:
            release.set()
            await owner

        assert result is False
        assert elapsed < 2.0
        assert connects == []  # nothing was started, so nothing is left owning a session

    @pytest.mark.asyncio
    async def test_download_file_try_paths_first_succeeds(self, patch_ftp_port, tmp_path):
        """download_file_try_paths_async succeeds on first path."""
        server = patch_ftp_port
        server.add_file("cache/try1.bin", b"first path")
        local = tmp_path / "try.bin"
        result = await download_file_try_paths_async(
            "127.0.0.1",
            "12345678",
            ["/cache/try1.bin", "/cache/try2.bin"],
            local,
            printer_model="X1C",
        )
        assert result is True
        assert local.read_bytes() == b"first path"

    @pytest.mark.asyncio
    async def test_download_file_try_paths_fallback(self, patch_ftp_port, tmp_path):
        """download_file_try_paths_async falls back to second path."""
        server = patch_ftp_port
        server.add_file("cache/second.bin", b"second path")
        local = tmp_path / "fallback.bin"
        result = await download_file_try_paths_async(
            "127.0.0.1",
            "12345678",
            ["/cache/missing.bin", "/cache/second.bin"],
            local,
            printer_model="X1C",
        )
        assert result is True
        assert local.read_bytes() == b"second path"

    @pytest.mark.asyncio
    async def test_list_files_async_success(self, patch_ftp_port):
        """list_files_async returns file list."""
        server = patch_ftp_port
        server.add_file("cache/listed.bin", b"data")
        result = await list_files_async(
            "127.0.0.1",
            "12345678",
            "/cache",
            timeout=30.0,
            printer_model="X1C",
        )
        names = {f["name"] for f in result}
        assert "listed.bin" in names

    @pytest.mark.asyncio
    async def test_delete_file_async_success(self, patch_ftp_port):
        """delete_file_async deletes a file."""
        from backend.app.services.bambu_ftp import DeleteResult

        server = patch_ftp_port
        server.add_file("cache/to_async_del.bin", b"delete me")
        result = await delete_file_async(
            "127.0.0.1",
            "12345678",
            "/cache/to_async_del.bin",
            printer_model="X1C",
        )
        assert result == DeleteResult.DELETED
        assert not server.file_exists("cache/to_async_del.bin")

    @pytest.mark.asyncio
    async def test_delete_file_async_not_found(self, patch_ftp_port):
        """delete_file_async distinguishes 550 from real failure (#1721)."""
        from backend.app.services.bambu_ftp import DeleteResult

        result = await delete_file_async(
            "127.0.0.1",
            "12345678",
            "/cache/never_existed.bin",
            printer_model="X1C",
        )
        assert result == DeleteResult.NOT_FOUND


# ---------------------------------------------------------------------------
# TestFailureScenarios
# ---------------------------------------------------------------------------
class TestFailureScenarios:
    """Regression tests for known FTP failure modes."""

    def test_550_caught_by_broad_except(self, ftp_client_factory, ftp_server, tmp_path):
        """550 error_perm is caught by (OSError, ftplib.Error) handler.

        Regression: error_perm is a subclass of ftplib.Error, so the
        broad except clause in upload_file catches it correctly.
        """
        ftp_server.inject_failure("STOR", 550, "Permission denied.")
        local = tmp_path / "test.bin"
        local.write_bytes(b"data")
        client = ftp_client_factory()
        client.connect()
        result = client.upload_file(local, "/cache/test.bin")
        assert result is False
        client.disconnect()

    def test_zero_byte_download_detected(self, ftp_client_factory, ftp_server, tmp_path):
        """0-byte download is detected and file is cleaned up.

        Regression: Prior to fix, 0-byte downloads were reported as success.
        """
        ftp_server.add_file("cache/zero.bin", b"")
        local = tmp_path / "zero.bin"
        client = ftp_client_factory()
        client.connect()
        result = client.download_to_file("/cache/zero.bin", local)
        assert result is False
        assert not local.exists()
        client.disconnect()

    def test_connection_refused_handled(self):
        """Connection refused is handled gracefully."""
        client = BambuFTPClient("127.0.0.1", "12345678", timeout=2.0)
        client.FTP_PORT = 1  # Almost certainly not listening
        assert client.connect() is False

    def test_auth_failure_530(self, ftp_client_factory, ftp_server):
        """530 authentication failure returns False."""
        ftp_server.inject_failure("PASS", 530, "Login incorrect.")
        client = ftp_client_factory()
        result = client.connect()
        assert result is False

    def test_retr_550_handled(self, ftp_client_factory, ftp_server):
        """RETR 550 (file not found) returns None."""
        ftp_server.inject_failure("RETR", 550, "File not found.")
        ftp_server.add_file("cache/exists.bin", b"data")
        client = ftp_client_factory()
        client.connect()
        result = client.download_file("/cache/exists.bin")
        assert result is None
        client.disconnect()

    def test_cwd_550_handled(self, ftp_client_factory, ftp_server):
        """CWD 550 is handled in list_files."""
        ftp_server.inject_failure("CWD", 550, "Directory not found.")
        client = ftp_client_factory()
        client.connect()
        result = client.list_files("/nonexistent")
        assert result == []
        client.disconnect()

    def test_stor_553_handled(self, ftp_client_factory, ftp_server, tmp_path):
        """STOR 553 (no SD card) handled gracefully."""
        ftp_server.inject_failure("STOR", 553, "Could not create file.")
        local = tmp_path / "test.bin"
        local.write_bytes(b"test")
        client = ftp_client_factory()
        client.connect()
        result = client.upload_file(local, "/cache/test.bin")
        assert result is False
        client.disconnect()

    def test_diagnose_storage_cwd_failure_doesnt_propagate(self, ftp_client_factory, ftp_server):
        """diagnose_storage CWD failure doesn't crash the whole operation.

        Regression: diagnose_storage() was called in the upload path and
        a CWD failure would propagate and crash the upload.
        """
        ftp_server.inject_failure("CWD", 550, "No such directory.", count=2)
        client = ftp_client_factory()
        client.connect()
        diag = client.diagnose_storage()
        # Should still return results (with errors noted)
        assert diag["connected"] is True
        assert len(diag["errors"]) > 0
        client.disconnect()

    def test_failure_injection_count_decrements(self, ftp_client_factory, ftp_server):
        """Failure injection with count decrements and eventually succeeds."""
        ftp_server.add_file("cache/retry.bin", b"data after retry")
        ftp_server.inject_failure("RETR", 550, "Temporary error.", count=1)
        client = ftp_client_factory()
        client.connect()
        # First attempt fails
        result1 = client.download_file("/cache/retry.bin")
        assert result1 is None
        # Second attempt succeeds (failure count exhausted)
        result2 = client.download_file("/cache/retry.bin")
        assert result2 == b"data after retry"
        client.disconnect()

    def test_upload_skips_voidresp(self, ftp_client_factory, ftp_server, tmp_path):
        """Upload returns True without calling voidresp() for any model.

        voidresp() is skipped for all models: A1 printers hang on it,
        H2D printers delay the 226 response by 30+ seconds, and X1C/P1S
        gain nothing from waiting. The file is on the SD card once
        sendall() returns.
        """
        content = b"voidresp test data"
        local = tmp_path / "voidresp_test.3mf"
        local.write_bytes(content)
        for model in ("X1C", "A1", "H2D", None):
            client = ftp_client_factory(printer_model=model)
            client.connect()
            result = client.upload_file(local, "/cache/voidresp_test.3mf")
            assert result is True, f"Upload failed for model={model}"
            client.disconnect()
            # Verify the file is actually on the server (poll with backoff)
            _wait_for_server_file(ftp_server, "cache/voidresp_test.3mf", content)
            client2 = ftp_client_factory()
            client2.connect()
            downloaded = client2.download_file("/cache/voidresp_test.3mf")
            assert downloaded == content, f"Content mismatch for model={model}"
            client2.disconnect()


# ---------------------------------------------------------------------------
# Short-circuit retries on 550 (#972)
# ---------------------------------------------------------------------------
class TestFileNotOnPrinterShortCircuit:
    """FileNotOnPrinterError must bypass the retry budget.

    Before this fix, a 3MF path that wasn't on the printer (550) cost
    `ftp_retry_count + 1` attempts × `ftp_retry_delay` seconds per candidate
    path. With ftp_retry_count=10 and four candidate paths, that's ~22 min
    of dead retries before the real path is tried. #972 in the wild showed
    48 min of retrying paths that didn't exist.
    """

    async def test_with_ftp_retry_propagates_file_not_on_printer_without_retrying(self):
        """with_ftp_retry raises FileNotOnPrinterError on first attempt.

        Verifies non_retry_exceptions short-circuits before the retry loop
        has a chance to sleep and try again.
        """
        attempts = {"n": 0}

        async def always_missing(*_args, **_kwargs):
            attempts["n"] += 1
            raise FileNotOnPrinterError("/cache/absent.3mf: 550")

        with pytest.raises(FileNotOnPrinterError):
            await with_ftp_retry(
                always_missing,
                max_retries=10,
                retry_delay=0.01,
                operation_name="test 550 short-circuit",
                non_retry_exceptions=(FileNotOnPrinterError,),
            )

        assert attempts["n"] == 1, "550 must not trigger any retry"

    async def test_with_ftp_retry_still_retries_transient_errors(self):
        """Non-550 exceptions continue to retry up to max_retries + 1."""
        attempts = {"n": 0}

        async def flaky(*_args, **_kwargs):
            attempts["n"] += 1
            raise TimeoutError("transient")

        result = await with_ftp_retry(
            flaky,
            max_retries=2,
            retry_delay=0.01,
            operation_name="test transient retries",
            non_retry_exceptions=(FileNotOnPrinterError,),
        )

        assert result is None
        assert attempts["n"] == 3, "Transient errors should retry to exhaustion"
