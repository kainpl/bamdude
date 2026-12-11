"""What we check about a file after handing it to the printer.

Until now: nothing. The two paths where a 3MF *arrives* both gained a ZIP check
after uvloop silently truncated one (``inv-vp-ftp-asyncio-loop``); the path it
*leaves* by had no check at all. A 226 says the printer finished reading the
stream, not that what it stored is what we sent.

⚠️ Size, not a hash. The printer's FTP exposes no digest of what it stored, so
bit-rot stays out of reach. A transfer that stopped early does not — and that is
the failure this codebase has actually had.

⚠️ Three verdicts, not two. A printer whose FTP has no ``SIZE`` must not read as
a failed upload; ``unknown`` leaves the caller where it was before the probe
existed. Turning it into a failure would break uploads that work today, to
protect against a truncation nobody has evidence of on that model.
"""

from __future__ import annotations

import ftplib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from backend.app.services import bambu_ftp
from backend.app.services.bambu_ftp import BambuFTPClient
from backend.app.services.printer_file_lanes import WorkerCancelled

PAYLOAD = b"x" * 5000


@pytest.fixture
def local_file(tmp_path: Path) -> Path:
    p = tmp_path / "plate.3mf"
    p.write_bytes(PAYLOAD)
    return p


def _client(*, server_size: int | None, voidresp: Exception | None = None) -> BambuFTPClient:
    """A client whose transfer always succeeds, so only the checks after it vary."""
    c = BambuFTPClient("192.168.0.9", "00000000")
    ftp = MagicMock()
    conn = MagicMock()
    ftp.transfercmd.return_value = conn
    ftp.sock.gettimeout.return_value = 30
    if voidresp is not None:
        ftp.voidresp.side_effect = voidresp
    else:
        ftp.voidresp.return_value = "226 Transfer complete"
    if server_size is None:
        ftp.size.side_effect = ftplib.error_perm("500 Unknown command")
    else:
        ftp.size.return_value = server_size
    c._ftp = ftp
    return c


class TestTheAcknowledgedUpload:
    def test_a_matching_size_is_accepted(self, local_file: Path) -> None:
        assert _client(server_size=len(PAYLOAD)).upload_file(local_file, "/plate.3mf") is True

    def test_a_short_file_is_refused_even_though_the_printer_said_226(self, local_file: Path) -> None:
        """⚠️ The case that had no check at all. Returning True here is what puts
        a truncated 3MF in front of start_print, which fails a plate in rather
        than at the door."""
        assert _client(server_size=len(PAYLOAD) - 100).upload_file(local_file, "/plate.3mf") is False

    def test_a_printer_that_cannot_answer_SIZE_still_uploads(self, local_file: Path) -> None:
        """No probe, no verdict, no regression — this is how every model that
        lacks SIZE keeps working."""
        assert _client(server_size=None).upload_file(local_file, "/plate.3mf") is True


class TestBinaryMode:
    """The manual STOR asks for binary mode first, as ``storbinary()`` would (upstream #3853)."""

    def test_type_i_goes_before_the_transfer(self, local_file: Path) -> None:
        client = _client(server_size=len(PAYLOAD))
        ftp = client._ftp

        assert client.upload_file(local_file, "/plate.3mf") is True
        names = [(name, args) for name, args, _kwargs in ftp.method_calls if name in ("sendcmd", "transfercmd")]
        assert names[:2] == [("sendcmd", ("TYPE I",)), ("transfercmd", ("STOR /plate.3mf",))]

    def test_upload_bytes_asks_for_it_too(self) -> None:
        client = _client(server_size=len(PAYLOAD))
        ftp = client._ftp

        client.upload_bytes(PAYLOAD, "/plate.bin")
        names = [(name, args) for name, args, _kwargs in ftp.method_calls if name in ("sendcmd", "transfercmd")]
        assert names[:2] == [("sendcmd", ("TYPE I",)), ("transfercmd", ("STOR /plate.bin",))]


class TestWhenTheConfirmationNeverArrives:
    """No 226 read. The old code proceeded on the reasoning that "the data was
    sent on our side and the printer may still have written the file" — which is
    a guess the probe can settle."""

    def test_it_proceeds_when_the_size_is_right(self, local_file: Path) -> None:
        """H2D can take 30+ s to send 226; a timeout here is routine and the
        file is usually fine. Now that is checked rather than assumed."""
        client = _client(server_size=len(PAYLOAD), voidresp=TimeoutError("no 226"))

        assert client.upload_file(local_file, "/plate.3mf") is True

    def test_it_refuses_when_the_size_is_wrong(self, local_file: Path) -> None:
        """⚠️ The worst path to be wrong on: nothing confirmed the write AND the
        copy is short."""
        client = _client(server_size=1, voidresp=TimeoutError("no 226"))

        assert client.upload_file(local_file, "/plate.3mf") is False

    def test_it_still_proceeds_when_the_size_is_unknowable(self, local_file: Path) -> None:
        client = _client(server_size=None, voidresp=TimeoutError("no 226"))

        assert client.upload_file(local_file, "/plate.3mf") is True

    @pytest.mark.parametrize(
        ("completion_error", "size_replies", "accepted"),
        [
            (TimeoutError("no 226"), ["226 Transfer complete", "213 17"], False),
            (
                UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
                [ftplib.error_temp("450 file still being flushed"), "213 17"],
                False,
            ),
            (TimeoutError("no 226"), ["226 Transfer complete", f"213 {len(PAYLOAD)}"], True),
            (TimeoutError("no 226"), [ftplib.error_perm("500 Unknown command")] * 2, True),
        ],
        ids=["late-226-then-short", "temporary-refusal-then-short", "late-226-then-exact", "size-unsupported"],
    )
    def test_h2d_rechecks_when_first_size_is_unknown(self, local_file, completion_error, size_replies, accepted):
        client = _client(server_size=None, voidresp=completion_error)
        client.printer_model = "H2D"
        ftp = client._ftp
        # The first reply is the binary-mode request's, before the transfer (upstream #3853).
        ftp.sendcmd.side_effect = ["200 Type set to I.", *size_replies]
        ftp.size.side_effect = lambda path: ftplib.FTP.size(ftp, path)

        assert client.upload_file(local_file, "/plate.3mf") is accepted
        assert ftp.sendcmd.call_args_list == [call("TYPE I")] + [call("SIZE /plate.3mf")] * 2
        if accepted:
            assert client.failure is None
        else:
            assert client.failure.kind == "truncated"


@pytest.mark.parametrize(
    ("sizes", "accepted", "probes"),
    [([0, 500, len(PAYLOAD)], True, 3), ([1] * 4, False, 3), ([None], False, 1), ([17], None, 1)],
    ids=["flushes-late", "stays-short", "size-unavailable", "worker-cancelled"],
)
def test_a1_without_226_verifies_the_copy_on_one_fresh_session(local_file, monkeypatch, sizes, accepted, probes):
    client = _client(server_size=None, voidresp=TimeoutError("no 226"))
    client.printer_model = "A1"
    old = client._ftp
    fresh = MagicMock()
    fresh.size.side_effect = sizes
    ticks = 0.0

    def sleep(seconds):
        nonlocal ticks
        ticks += seconds

    def connect():
        old.close.assert_called_once()
        assert client._ftp is None
        client._ftp = fresh
        return True

    monkeypatch.setattr(bambu_ftp, "time", SimpleNamespace(monotonic=lambda: ticks, sleep=sleep))
    monkeypatch.setattr(bambu_ftp, "A1_UPLOAD_SIZE_WAIT", 12.0, raising=False)
    reopen = MagicMock(side_effect=connect)
    monkeypatch.setattr(client, "connect", reopen)

    def checkpoint():
        if accepted is None and ticks:
            raise WorkerCancelled("restore")

    if accepted is None:
        with pytest.raises(WorkerCancelled, match="restore"):
            client.upload_file(local_file, "/plate.3mf", checkpoint=checkpoint)
    else:
        assert client.upload_file(local_file, "/plate.3mf") is accepted
    reopen.assert_called_once()
    old.size.assert_not_called()
    fresh.voidcmd.assert_called_once_with("TYPE I")
    assert fresh.size.call_count == probes
    if accepted is False:
        assert client.failure.kind == ("truncated" if sizes[0] is not None else "network")


def test_a1_mini_malformed_size_fails_with_a_typed_report(local_file, monkeypatch):
    client = _client(server_size=None, voidresp=TimeoutError("no 226"))
    client.printer_model = "A1 Mini"
    old = client._ftp
    fresh = MagicMock()
    fresh.sendcmd.return_value = "213 unavailable"
    fresh.size.side_effect = lambda path: ftplib.FTP.size(fresh, path)

    def reopen():
        old.close.assert_called_once()
        client._ftp = fresh
        return True

    monkeypatch.setattr(client, "connect", reopen)

    assert client.upload_file(local_file, "/plate.3mf") is False
    assert client.failure.kind == "network"
    fresh.sendcmd.assert_called_once_with("SIZE /plate.3mf")
    old.size.assert_not_called()


class TestWhenThePrinterRejectsTheTransfer:
    """The branch that already probed — 426 on some P2S firmware, which is
    either a truncated file or noise from the TLS close racing the 226."""

    def test_a_matching_size_makes_it_noise(self, local_file: Path) -> None:
        client = _client(server_size=len(PAYLOAD), voidresp=ftplib.error_temp("426 Failure reading network stream"))

        assert client.upload_file(local_file, "/plate.3mf") is True

    def test_a_mismatch_makes_it_real(self, local_file: Path) -> None:
        client = _client(server_size=17, voidresp=ftplib.error_temp("426 Failure reading network stream"))

        assert client.upload_file(local_file, "/plate.3mf") is False


class TestTheProbeItself:
    def test_it_asks_the_printer_exactly_once(self, local_file: Path) -> None:
        """⚠️ Budget. This runs on the session that uploaded, and a second
        round-trip to this daemon is not free — a separate connection for the
        check is how the printer's FTP was wedged during the tunnel work. The
        verdict carries the size so no caller asks twice."""
        client = _client(server_size=len(PAYLOAD))

        client.upload_file(local_file, "/plate.3mf")

        assert client._ftp.size.call_count == 1

    def test_the_verdict_reports_what_it_saw(self) -> None:
        client = _client(server_size=4096)

        assert client._uploaded_size_verdict("/f.3mf", 4096) == ("ok", 4096)
        assert client._uploaded_size_verdict("/f.3mf", 9000) == ("truncated", 4096)

    def test_an_unanswerable_probe_carries_no_size(self) -> None:
        assert _client(server_size=None)._uploaded_size_verdict("/f.3mf", 10) == ("unknown", None)
