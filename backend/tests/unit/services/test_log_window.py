"""The support pack's log window: the last 24 hours across the daily rotation."""

import io
from datetime import datetime, timedelta

import pytest

from backend.app.services.log_window import write_log_window


def _line(ts: datetime, message: str) -> str:
    return f"{ts:%Y-%m-%d %H:%M:%S},{ts.microsecond // 1000:03d} INFO [mod] {message}\n"


def _write(path, *lines: str) -> None:
    path.write_bytes("".join(lines).encode("utf-8"))


def _archive(tmp_path, day: datetime):
    return tmp_path / f"bamdude-{day:%Y-%m-%d}.log"


def _run(tmp_path, now, **kwargs):
    target = io.BytesIO()
    window = write_log_window(tmp_path, target, kwargs.pop("sensitive", {}), now=now, **kwargs)
    return window, target.getvalue().decode("utf-8")


def test_keeps_only_last_24_hours(tmp_path):
    now = datetime(2026, 12, 5, 12, 0)
    _write(
        _archive(tmp_path, now - timedelta(days=1)),
        _line(now - timedelta(hours=30), "too old"),
        _line(now - timedelta(hours=23), "yesterday afternoon"),
    )
    _write(tmp_path / "bamdude.log", _line(now - timedelta(hours=1), "an hour ago"))

    window, text = _run(tmp_path, now)

    assert "too old" not in text
    assert text.index("yesterday afternoon") < text.index("an hour ago")
    assert window.start == now - timedelta(hours=23)
    assert window.end == now - timedelta(hours=1)
    assert window.truncated is False
    assert window.reason is None


def test_window_spans_midnight(tmp_path):
    now = datetime(2026, 12, 5, 0, 5)
    _write(
        _archive(tmp_path, now - timedelta(days=1)),
        _line(datetime(2026, 12, 4, 0, 1), "before the window"),
        _line(datetime(2026, 12, 4, 23, 0), "late yesterday"),
    )
    _write(tmp_path / "bamdude.log", _line(datetime(2026, 12, 5, 0, 1), "just after midnight"))

    _, text = _run(tmp_path, now)

    assert "before the window" not in text
    assert "late yesterday" in text
    assert "just after midnight" in text


def test_continuation_lines_stay_with_parent(tmp_path):
    now = datetime(2026, 12, 5, 12, 0)
    _write(
        tmp_path / "bamdude.log",
        _line(now - timedelta(hours=24, minutes=1), "old failure"),
        "Traceback (most recent call last):\n",
        "  File old.py, line 1\n",
        "OldError: boom\n",
        _line(now - timedelta(hours=2), "new failure"),
        "Traceback (most recent call last):\n",
        "  File new.py, line 1\n",
        "NewError: boom\n",
    )

    _, text = _run(tmp_path, now)

    assert "old.py" not in text and "OldError" not in text
    assert "new failure\nTraceback (most recent call last):\n  File new.py, line 1\nNewError: boom\n" in text


@pytest.mark.parametrize("slack", [0, 5], ids=["cap_at_line_start", "cap_inside_a_line"])
def test_raw_cap_keeps_newest(tmp_path, slack):
    now = datetime(2026, 12, 5, 12, 0)
    lines = [_line(now - timedelta(hours=h), f"entry {h:02d}") for h in (3, 2, 1)]
    _write(tmp_path / "bamdude.log", *lines)
    two = len(lines[1].encode()) + len(lines[2].encode())

    window, text = _run(tmp_path, now, max_raw_bytes=two + slack)

    assert "entry 03" not in text
    assert "entry 02" in text and "entry 01" in text
    assert window.truncated is True
    assert window.reason == "raw_cap"
    assert window.raw_bytes == two


def test_raw_cap_spent_on_today_drops_the_archive(tmp_path):
    now = datetime(2026, 12, 5, 12, 0)
    _write(_archive(tmp_path, now - timedelta(days=1)), _line(now - timedelta(hours=20), "archived"))
    today = _line(now - timedelta(hours=1), "today")
    _write(tmp_path / "bamdude.log", today)

    window, text = _run(tmp_path, now, max_raw_bytes=len(today.encode()))

    assert "archived" not in text and "today" in text
    assert window.truncated is True and window.reason == "raw_cap"


def test_sanitizes_known_values(tmp_path):
    now = datetime(2026, 12, 5, 12, 0)
    _write(tmp_path / "bamdude.log", _line(now - timedelta(minutes=5), "Printer-X went offline"))

    _, text = _run(tmp_path, now, sensitive={"Printer-X": "[PRINTER]"})

    assert "Printer-X" not in text
    assert "[PRINTER]" in text


def test_missing_archive_is_fine(tmp_path):
    now = datetime(2026, 12, 5, 12, 0)
    _write(tmp_path / "bamdude.log", _line(now - timedelta(hours=2), "only today"))

    window, text = _run(tmp_path, now)

    assert "only today" in text
    assert window.truncated is False


def test_no_log_at_all_is_an_empty_window(tmp_path):
    window, text = _run(tmp_path, datetime(2026, 12, 5, 12, 0))

    assert text == ""
    assert window.start is None and window.end is None and window.raw_bytes == 0


class _CountingFile(io.FileIO):
    """A raw file that counts what is read from it, per file name."""

    reads: dict[str, int] = {}

    def readinto(self, buffer):
        n = super().readinto(buffer)
        name = str(self.name).replace("\\", "/").rsplit("/", 1)[-1]
        _CountingFile.reads[name] = _CountingFile.reads.get(name, 0) + (n or 0)
        return n


@pytest.fixture
def counted(monkeypatch):
    from backend.app.services import log_window

    _CountingFile.reads = {}
    monkeypatch.setattr(
        log_window, "open", lambda path, mode="rb": io.BufferedReader(_CountingFile(path, "r")), raising=False
    )
    return _CountingFile.reads


def _old_bulk(now: datetime, count: int) -> list[str]:
    return [_line(now - timedelta(hours=30), f"old {n:06d} " + "x" * 80) for n in range(count)]


def test_the_archive_is_read_only_as_far_as_the_budget_reaches(tmp_path, counted):
    now = datetime(2026, 12, 5, 12, 0)
    archive = _archive(tmp_path, now - timedelta(days=1))
    _write(archive, *_old_bulk(now, 40_000), _line(now - timedelta(hours=20), "in the window"))
    _write(tmp_path / "bamdude.log", _line(now - timedelta(hours=1), "today"))
    budget = 256 * 1024

    window, text = _run(tmp_path, now, max_raw_bytes=budget)

    assert "in the window" in text and "today" in text and "old 0" not in text
    assert window.truncated is False
    assert archive.stat().st_size > 12 * budget
    assert counted[archive.name] < 2 * budget


def test_a_spent_budget_only_peeks_at_the_archive(tmp_path, counted):
    now = datetime(2026, 12, 5, 12, 0)
    archive = _archive(tmp_path, now - timedelta(days=1))
    _write(archive, *_old_bulk(now, 40_000))
    today = _line(now - timedelta(hours=1), "today")
    _write(tmp_path / "bamdude.log", today)

    window, text = _run(tmp_path, now, max_raw_bytes=len(today.encode()))

    assert text == today
    # Nothing in the archive is inside the window, so the cap cut nothing.
    assert window.truncated is False
    assert counted[archive.name] < 256 * 1024
