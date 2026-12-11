"""Unit tests for scheduled local backup service (upstream Bambuddy #884).

Adapted to BamDude rebrand:
- New filename prefix `bamdude-backup-` is the canonical one.
- Legacy upstream prefix `bambuddy-backup-` is still accepted by all read paths
  (list / resolve / delete / prune) so users who migrated from Bambuddy with
  pre-existing manual backups can still see and manage them.
"""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services.local_backup import LocalBackupService, _local_zone


class TestCalculateNextRun:
    """Tests for _calculate_next_run scheduling logic."""

    def test_hourly_returns_next_full_hour(self):
        service = LocalBackupService()
        now = datetime(2026, 4, 12, 14, 30, 0, tzinfo=timezone.utc)
        with patch("backend.app.services.local_backup.datetime") as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            result = service._calculate_next_run("hourly", "03:00")
        assert result.hour == 15
        assert result.minute == 0

    def test_daily_before_target_time_schedules_today(self):
        service = LocalBackupService()
        now = datetime(2026, 4, 12, 2, 0, 0, tzinfo=timezone.utc)
        with patch("backend.app.services.local_backup.datetime") as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            result = service._calculate_next_run("daily", "03:00")
        assert result.day == 12
        assert result.hour == 3

    def test_daily_after_target_time_schedules_tomorrow(self):
        service = LocalBackupService()
        now = datetime(2026, 4, 12, 4, 0, 0, tzinfo=timezone.utc)
        with patch("backend.app.services.local_backup.datetime") as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            result = service._calculate_next_run("daily", "03:00")
        assert result.day == 13
        assert result.hour == 3

    def test_weekly_without_a_backup_runs_at_the_next_time(self):
        # Upstream #3810: a first weekly backup was a week and a bit away, every start.
        service = LocalBackupService()
        now = datetime(2026, 4, 12, 2, 0, 0, tzinfo=timezone.utc)
        with patch("backend.app.services.local_backup.datetime") as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            result = service._calculate_next_run("weekly", "03:00")
        expected = datetime(2026, 4, 12, 3, 0, 0, tzinfo=timezone.utc)
        assert result == expected

    def test_weekly_after_target_time_without_a_backup_runs_tomorrow(self):
        service = LocalBackupService()
        now = datetime(2026, 4, 12, 4, 0, 0, tzinfo=timezone.utc)
        with patch("backend.app.services.local_backup.datetime") as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            result = service._calculate_next_run("weekly", "03:00")
        expected = datetime(2026, 4, 13, 3, 0, 0, tzinfo=timezone.utc)
        assert result == expected

    def test_invalid_time_defaults_to_0300(self):
        service = LocalBackupService()
        now = datetime(2026, 4, 12, 2, 0, 0, tzinfo=timezone.utc)
        with patch("backend.app.services.local_backup.datetime") as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            result = service._calculate_next_run("daily", "invalid")
        assert result.hour == 3
        assert result.minute == 0

    def test_unknown_schedule_type_defaults_to_daily(self):
        service = LocalBackupService()
        now = datetime(2026, 4, 12, 2, 0, 0, tzinfo=timezone.utc)
        with patch("backend.app.services.local_backup.datetime") as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            result = service._calculate_next_run("every_5_min", "03:00")
        # Should fall through to daily behavior (time-based)
        assert result.hour == 3


class TestLocalZone:
    """Tests for scheduled-backup HH:MM timezone resolution (#1602 follow-up)."""

    def test_unset_tz_falls_back_to_utc(self, monkeypatch):
        monkeypatch.delenv("TZ", raising=False)
        assert _local_zone() is timezone.utc

    def test_blank_tz_falls_back_to_utc(self, monkeypatch):
        monkeypatch.setenv("TZ", "   ")
        assert _local_zone() is timezone.utc

    def test_unrecognised_tz_falls_back_to_utc(self, monkeypatch):
        # A bogus zone name must never crash the scheduler — UTC fallback.
        monkeypatch.setenv("TZ", "Not/AZone")
        assert _local_zone() is timezone.utc

    def test_valid_tz_resolves_to_zoneinfo(self, monkeypatch):
        # Requires the IANA tz database (system zoneinfo or the tzdata wheel).
        # Skipped on hosts without it (e.g. bare Windows) rather than failing —
        # production Linux/Docker always has it.
        pytest.importorskip("tzdata")
        from zoneinfo import ZoneInfo

        monkeypatch.setenv("TZ", "Europe/Kyiv")
        zone = _local_zone()
        assert isinstance(zone, ZoneInfo)
        assert str(zone) == "Europe/Kyiv"

    def test_daily_interpreted_in_local_tz(self, monkeypatch):
        # 03:00 in UTC+3 (Europe/Kyiv summer) == 00:00 UTC. At 01:00 UTC the
        # next 03:00-local is 5 hours out -> 06:00 UTC same day.
        pytest.importorskip("tzdata")
        service = LocalBackupService()
        monkeypatch.setenv("TZ", "Europe/Kyiv")
        now = datetime(2026, 7, 4, 1, 0, 0, tzinfo=timezone.utc)  # 04:00 Kyiv
        with patch("backend.app.services.local_backup.datetime") as mock_dt:
            mock_dt.now.return_value = now
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            result = service._calculate_next_run("daily", "03:00")
        # 03:00 Kyiv already passed today (it's 04:00) -> tomorrow 03:00 Kyiv.
        # 03:00 Kyiv (UTC+3) == 00:00 UTC on 2026-07-05.
        assert result == datetime(2026, 7, 5, 0, 0, 0, tzinfo=timezone.utc)


class TestPruneBackups:
    """Tests for backup retention pruning."""

    def test_prune_keeps_retention_count(self, tmp_path):
        service = LocalBackupService()
        for i in range(5):
            f = tmp_path / f"bamdude-backup-20260412-{i:06d}.zip"
            f.write_text(f"backup{i}")
        service._prune_backups(tmp_path, retention=3)
        remaining = list(tmp_path.glob("bamdude-backup-*.zip"))
        assert len(remaining) == 3

    def test_prune_noop_when_under_retention(self, tmp_path):
        service = LocalBackupService()
        for i in range(2):
            f = tmp_path / f"bamdude-backup-20260412-{i:06d}.zip"
            f.write_text(f"backup{i}")
        service._prune_backups(tmp_path, retention=5)
        remaining = list(tmp_path.glob("bamdude-backup-*.zip"))
        assert len(remaining) == 2

    def test_prune_only_touches_matching_files(self, tmp_path):
        service = LocalBackupService()
        for i in range(3):
            f = tmp_path / f"bamdude-backup-20260412-{i:06d}.zip"
            f.write_text(f"backup{i}")
        other = tmp_path / "other_file.txt"
        other.write_text("keep me")
        service._prune_backups(tmp_path, retention=1)
        assert other.exists()
        remaining = list(tmp_path.glob("bamdude-backup-*.zip"))
        assert len(remaining) == 1

    def test_prune_includes_legacy_prefix(self, tmp_path):
        """Pre-existing `bambuddy-backup-*` files count toward retention too."""
        service = LocalBackupService()
        # Mix new + legacy filenames; want to confirm both are pruned
        names = [
            "bamdude-backup-20260412-000001.zip",
            "bambuddy-backup-20260412-000002.zip",
            "bamdude-backup-20260412-000003.zip",
            "bambuddy-backup-20260412-000004.zip",
        ]
        for n in names:
            (tmp_path / n).write_text(n)
        service._prune_backups(tmp_path, retention=2)
        remaining = sorted(p.name for p in tmp_path.iterdir())
        assert len(remaining) == 2

    def test_prune_removes_half_written_backups(self, tmp_path):
        """Audit 1.4.0 C53: a crash leaves the ZIP being written beside the backups, under a name nothing else
        would ever delete."""
        service = LocalBackupService()
        whole = tmp_path / "bamdude-backup-20260412-000001.zip"
        whole.write_text("whole")
        fragment = tmp_path / ".bamdude-backup-20260412-000002.zip.k3j9x2.tmp"
        fragment.write_text("half")
        other = tmp_path / ".someone-else.zip.tmp"
        other.write_text("keep me")
        service._prune_backups(tmp_path, retention=5)
        assert not fragment.exists()
        assert whole.exists() and other.exists()

    def test_the_fragment_is_what_the_zip_writer_leaves(self, tmp_path):
        from backend.app.core.db_portable import _staged_output
        from backend.app.services.local_backup import _is_backup_filename, _is_backup_fragment

        with _staged_output(tmp_path / "bamdude-backup-20260412-000001.zip") as staging:
            assert staging.parent == tmp_path
            assert _is_backup_fragment(staging.name) and not _is_backup_filename(staging.name)
            staging.write_bytes(b"zip")

    def test_a_backup_gone_since_the_listing_does_not_stop_the_prune(self, tmp_path, monkeypatch):
        from pathlib import Path

        service = LocalBackupService()
        for i in range(4):
            (tmp_path / f"bamdude-backup-20260412-{i:06d}.zip").write_text(f"backup{i}")
            os.utime(tmp_path / f"bamdude-backup-20260412-{i:06d}.zip", (1_000_000 + i, 1_000_000 + i))
        real_stat = Path.stat

        def stat(self, *args, **kwargs):
            if self.name == "bamdude-backup-20260412-000003.zip":
                raise FileNotFoundError(self)  # deleted between the listing and the stat
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)
        service._prune_backups(tmp_path, retention=2)
        monkeypatch.undo()
        remaining = sorted(p.name for p in tmp_path.iterdir())
        assert remaining == [
            "bamdude-backup-20260412-000001.zip",
            "bamdude-backup-20260412-000002.zip",
            "bamdude-backup-20260412-000003.zip",
        ]


class TestResolveBackupFile:
    """Tests for backup file resolution with path traversal protection."""

    def test_valid_filename(self, tmp_path):
        service = LocalBackupService()
        f = tmp_path / "bamdude-backup-20260412-120000.zip"
        f.write_text("data")
        result = service.resolve_backup_file(str(tmp_path), "bamdude-backup-20260412-120000.zip")
        assert result == f

    def test_legacy_prefix_accepted(self, tmp_path):
        service = LocalBackupService()
        f = tmp_path / "bambuddy-backup-20260412-120000.zip"
        f.write_text("data")
        result = service.resolve_backup_file(str(tmp_path), "bambuddy-backup-20260412-120000.zip")
        assert result == f

    def test_path_traversal_blocked(self, tmp_path):
        service = LocalBackupService()
        result = service.resolve_backup_file(str(tmp_path), "../etc/passwd")
        assert result is None

    def test_backslash_blocked(self, tmp_path):
        service = LocalBackupService()
        result = service.resolve_backup_file(str(tmp_path), "..\\etc\\passwd")
        assert result is None

    def test_dotdot_blocked(self, tmp_path):
        service = LocalBackupService()
        result = service.resolve_backup_file(str(tmp_path), "..bamdude-backup.zip")
        assert result is None

    def test_wrong_prefix_blocked(self, tmp_path):
        service = LocalBackupService()
        f = tmp_path / "evil-file.zip"
        f.write_text("data")
        result = service.resolve_backup_file(str(tmp_path), "evil-file.zip")
        assert result is None

    def test_nonexistent_file(self, tmp_path):
        service = LocalBackupService()
        result = service.resolve_backup_file(str(tmp_path), "bamdude-backup-20260412-120000.zip")
        assert result is None


class TestDeleteBackup:
    """Tests for backup deletion."""

    def test_delete_valid_backup(self, tmp_path):
        service = LocalBackupService()
        f = tmp_path / "bamdude-backup-20260412-120000.zip"
        f.write_text("data")
        result = service.delete_backup(str(tmp_path), "bamdude-backup-20260412-120000.zip")
        assert result["success"] is True
        assert not f.exists()

    def test_delete_legacy_backup(self, tmp_path):
        service = LocalBackupService()
        f = tmp_path / "bambuddy-backup-20260412-120000.zip"
        f.write_text("data")
        result = service.delete_backup(str(tmp_path), "bambuddy-backup-20260412-120000.zip")
        assert result["success"] is True
        assert not f.exists()

    def test_delete_nonexistent_backup(self, tmp_path):
        service = LocalBackupService()
        result = service.delete_backup(str(tmp_path), "bamdude-backup-20260412-120000.zip")
        assert result["success"] is False

    def test_delete_path_traversal_blocked(self, tmp_path):
        service = LocalBackupService()
        result = service.delete_backup(str(tmp_path), "../important.zip")
        assert result["success"] is False

    def test_a_refusal_names_its_reason(self, tmp_path, monkeypatch):
        """The route refuses by the reason, never by the English message (audit 1.4.0 C53)."""
        from pathlib import Path

        service = LocalBackupService()
        assert service.delete_backup(str(tmp_path), "../important.zip")["reason"] == "invalid_name"
        assert service.delete_backup(str(tmp_path), "bamdude-backup-20260412-120000.zip")["reason"] == "not_found"
        (tmp_path / "notes.txt").write_text("x")
        assert service.delete_backup(str(tmp_path), "notes.txt")["reason"] == "invalid_file"
        (tmp_path / "bamdude-backup-20260412-120000.zip").write_text("data")

        def locked(self, *args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(Path, "unlink", locked)
        refused = service.delete_backup(str(tmp_path), "bamdude-backup-20260412-120000.zip")
        assert (refused["reason"], refused["error"]) == ("unlink_failed", "[Errno 13] Permission denied")


class TestListBackups:
    """Tests for backup listing."""

    def test_list_empty_dir(self, tmp_path):
        service = LocalBackupService()
        result = service.list_backups(str(tmp_path))
        assert result == []

    def test_list_nonexistent_dir(self):
        service = LocalBackupService()
        result = service.list_backups("/nonexistent/path/12345")
        assert result == []

    def test_list_only_matching_files(self, tmp_path):
        service = LocalBackupService()
        (tmp_path / "bamdude-backup-20260412-120000.zip").write_text("a")
        (tmp_path / "bamdude-backup-20260412-130000.zip").write_text("bb")
        (tmp_path / "other-file.txt").write_text("ccc")
        result = service.list_backups(str(tmp_path))
        assert len(result) == 2
        assert all(
            r["filename"].startswith("bamdude-backup-") or r["filename"].startswith("bambuddy-backup-") for r in result
        )

    def test_list_includes_legacy_files(self, tmp_path):
        service = LocalBackupService()
        (tmp_path / "bamdude-backup-20260412-120000.zip").write_text("a")
        (tmp_path / "bambuddy-backup-20260412-130000.zip").write_text("b")
        result = service.list_backups(str(tmp_path))
        names = sorted(r["filename"] for r in result)
        assert names == ["bambuddy-backup-20260412-130000.zip", "bamdude-backup-20260412-120000.zip"]

    def test_list_sorted_newest_first(self, tmp_path):
        import time

        service = LocalBackupService()
        f1 = tmp_path / "bamdude-backup-20260412-120000.zip"
        f1.write_text("a")
        time.sleep(0.05)
        f2 = tmp_path / "bamdude-backup-20260412-130000.zip"
        f2.write_text("b")
        result = service.list_backups(str(tmp_path))
        assert result[0]["filename"] == "bamdude-backup-20260412-130000.zip"
        assert result[1]["filename"] == f1.name

    def test_list_includes_size(self, tmp_path):
        service = LocalBackupService()
        (tmp_path / "bamdude-backup-20260412-120000.zip").write_bytes(b"x" * 1024)
        result = service.list_backups(str(tmp_path))
        assert result[0]["size"] == 1024

    def test_a_backup_gone_since_the_listing_is_left_out(self, tmp_path, monkeypatch):
        from pathlib import Path

        service = LocalBackupService()
        (tmp_path / "bamdude-backup-20260412-120000.zip").write_text("a")
        (tmp_path / "bamdude-backup-20260412-130000.zip").write_text("b")
        (tmp_path / ".bamdude-backup-20260412-140000.zip.k3j9x2.tmp").write_text("half")
        real_stat = Path.stat

        def stat(self, *args, **kwargs):
            if self.name == "bamdude-backup-20260412-130000.zip":
                raise FileNotFoundError(self)  # a prune or a delete got there first
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)
        result = service.list_backups(str(tmp_path))
        assert [r["filename"] for r in result] == ["bamdude-backup-20260412-120000.zip"]


class TestGetStatus:
    """Tests for status reporting."""

    def test_initial_status(self):
        service = LocalBackupService()
        status = service.get_status()
        assert status["is_running"] is False
        assert status["last_backup_at"] is None
        assert status["last_status"] is None
        assert status["next_run"] is None

    @pytest.mark.asyncio
    async def test_a_scoped_status_reads_the_key_the_card_reads(self, monkeypatch):
        """Audit 1.4.0 C53 review r1: a reader without admin rights saw no outcome of the last backup at all: the
        route asked the status for a key it never had."""
        from types import SimpleNamespace

        from backend.app.api.routes import local_backup as routes
        from backend.app.services.local_backup import local_backup_service

        settings = {"enabled": True, "schedule": "daily", "time": "03:00", "retention": 5, "path": ""}
        monkeypatch.setattr(local_backup_service, "_load_settings", AsyncMock(return_value=settings))
        monkeypatch.setattr(local_backup_service, "_last_status", "failed")
        monkeypatch.setattr(local_backup_service, "_last_backup_at", "2026-12-11T01:00:00+00:00")
        scoped = await routes.get_status(current_user=SimpleNamespace(is_admin=False))
        assert scoped == {
            "enabled": True,
            "is_running": False,
            "last_backup_at": "2026-12-11T01:00:00+00:00",
            "last_status": "failed",
        }


class TestRunBackupDiagnosis:
    """A failed run must report WHY, not "[Errno 30] Read-only file system" (#2544)."""

    @pytest.mark.asyncio
    async def test_unwritable_dir_returns_the_diagnosis(self, tmp_path, monkeypatch):
        import errno
        from pathlib import Path

        from backend.app.services.local_backup import LocalBackupService

        service = LocalBackupService()
        backup_dir = tmp_path / "nas"

        def _boom(*_a, **_kw):
            raise OSError(errno.EROFS, "Read-only file system", str(backup_dir))

        monkeypatch.setattr(Path, "mkdir", _boom)
        monkeypatch.setattr("backend.app.services.backup_path.systemd_unit_name", lambda: "bamdude.service")

        result = await service.run_backup({"path": str(backup_dir), "retention": 5})

        assert result["success"] is False
        assert result["diagnosis"]["code"] == "sandboxed"
        assert "ProtectSystem=strict" in result["message"]
        assert service._last_status == "failed"
        assert service._last_message == result["message"]
        # The card says it in its language by the code (audit 1.4.0 C53): the run's answer and the status alike.
        failure = {"code": "sandboxed", "detail": result["diagnosis"]["detail"], "path": str(backup_dir)}
        assert result["failure"] == failure
        assert service.get_status()["last_failure"] == failure

    @pytest.mark.asyncio
    async def test_an_error_about_something_else_is_not_blamed_on_the_path(self, tmp_path, monkeypatch):
        """create_backup_zip also touches the MFA key and a temp dir; an OSError
        from those must not be reported as "your backup path is unwritable"."""
        import errno

        from backend.app.services.local_backup import LocalBackupService

        service = LocalBackupService()
        backup_dir = tmp_path / "backups"

        async def _boom(*_a, **_kw):
            raise OSError(errno.EACCES, "Permission denied", str(tmp_path / "elsewhere" / ".mfa_encryption_key"))

        monkeypatch.setattr("backend.app.api.routes.settings.create_backup_zip", _boom)

        result = await service.run_backup({"path": str(backup_dir), "retention": 5})

        assert result["success"] is False
        assert "diagnosis" not in result
        assert result["message"].startswith("Backup failed:")
        detail = str(OSError(errno.EACCES, "Permission denied", str(tmp_path / "elsewhere" / ".mfa_encryption_key")))
        assert result["failure"] == {"code": "backup_failed", "detail": detail, "path": None}
        assert service.get_status()["last_failure"] == result["failure"]

    @pytest.mark.asyncio
    async def test_a_backup_that_works_forgets_why_the_last_one_failed(self, tmp_path, monkeypatch):
        from backend.app.services.local_backup import LocalBackupService

        service = LocalBackupService()
        service._last_failure = {"code": "backup_failed", "detail": "earlier", "path": None}
        name = "bamdude-backup-20261211-030000.zip"

        async def create_backup_zip(output_path=None):
            (output_path / name).write_bytes(b"zip")
            return output_path / name, name

        monkeypatch.setattr("backend.app.api.routes.settings.create_backup_zip", create_backup_zip)
        result = await service.run_backup({"path": str(tmp_path), "retention": 5})
        assert result["success"] is True and "failure" not in result
        assert service.get_status()["last_failure"] is None

    @pytest.mark.asyncio
    async def test_a_run_while_one_runs_is_busy(self, tmp_path, monkeypatch):
        """Audit 1.4.0 C53 review r1: Run Now during a scheduled backup is refused as busy, as the backup lock's
        refusal is, so the card says so in its language, and the scheduler keeps its slot."""
        from backend.app.services.local_backup import LocalBackupService

        service = LocalBackupService()
        service._running = True
        create = AsyncMock()
        monkeypatch.setattr("backend.app.api.routes.settings.create_backup_zip", create)
        result = await service.run_backup({"path": str(tmp_path), "retention": 5})
        assert result["success"] is False and result["busy"] is True
        create.assert_not_awaited()
        assert service._running is True  # the refusal leaves the running backup's flag alone


def _at(now: datetime, schedule: str, time: str, last: datetime | None) -> datetime:
    service = LocalBackupService()
    with patch("backend.app.services.local_backup.datetime") as mock_dt:
        mock_dt.now.return_value = now
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        return service._calculate_next_run(schedule, time, last)


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class TestScheduleFromTheLastBackup:
    """Upstream #3810: the next run follows the last backup, so a restart can't push it out."""

    @pytest.fixture(autouse=True)
    def _utc_zone(self, monkeypatch):
        monkeypatch.setenv("TZ", "UTC")

    def test_weekly_backup_runs_a_week_after_the_last(self):
        assert _at(_utc(2026, 4, 14, 10), "weekly", "03:00", _utc(2026, 4, 12, 3, 1)) == _utc(2026, 4, 19, 3)

    def test_restarts_every_few_days_no_longer_push_it_out(self):
        last = _utc(2026, 4, 12, 3, 1)
        # Each start works it out again, and each lands on the same day.
        for restart in (_utc(2026, 4, 12, 17), _utc(2026, 4, 15, 12), _utc(2026, 4, 18, 20)):
            assert _at(restart, "weekly", "03:00", last) == _utc(2026, 4, 19, 3), restart

    def test_an_overdue_backup_runs_at_the_next_backup_time(self):
        assert _at(_utc(2026, 4, 12, 10), "weekly", "03:00", _utc(2026, 4, 1, 3)) == _utc(2026, 4, 13, 3)

    def test_a_manual_backup_in_the_day_keeps_the_next_morning(self):
        assert _at(_utc(2026, 4, 12, 15), "daily", "03:00", _utc(2026, 4, 12, 14)) == _utc(2026, 4, 13, 3)

    def test_a_daily_backup_is_not_run_twice_in_a_night(self):
        # Just after the 03:00 run wrote its file: tomorrow, not in a minute.
        assert _at(_utc(2026, 4, 12, 3, 2), "daily", "03:00", _utc(2026, 4, 12, 3, 1)) == _utc(2026, 4, 13, 3)

    def test_hourly_runs_the_next_full_hour_after_the_last(self):
        assert _at(_utc(2026, 4, 12, 14, 1), "hourly", "03:00", _utc(2026, 4, 12, 14, 0, 5)) == _utc(2026, 4, 12, 15)

    def test_a_slow_hourly_backup_does_not_skip_an_hour(self):
        # Started at 11:00, its file finished at 11:35: 12:00 still runs.
        assert _at(_utc(2026, 4, 12, 11, 35), "hourly", "03:00", _utc(2026, 4, 12, 11, 35)) == _utc(2026, 4, 12, 12)

    def test_a_file_dated_in_the_future_does_not_hold_backups_off(self):
        # A NAS clock ahead, or a copied file: at most one interval, not until then.
        future = _utc(2027, 4, 12, 3)
        assert _at(_utc(2026, 4, 12, 10), "daily", "03:00", future) == _utc(2026, 4, 13, 3)


class TestSchedulerAcrossRestarts:
    def _settings(self, tmp_path, schedule="weekly", time="03:00"):
        return {"enabled": True, "schedule": schedule, "time": time, "retention": 5, "path": str(tmp_path)}

    def _backup_file(self, tmp_path, when: datetime, name: str = "bamdude-backup-20260412-030100.zip") -> None:
        f = tmp_path / name
        f.write_bytes(b"zip")
        os.utime(f, (when.timestamp(), when.timestamp()))

    @pytest.mark.asyncio
    async def test_a_restart_plans_from_the_backup_on_disk(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TZ", "UTC")
        last = datetime.now(timezone.utc) - timedelta(days=3)
        self._backup_file(tmp_path, last)
        service = LocalBackupService()
        with patch.object(service, "_load_settings", AsyncMock(return_value=self._settings(tmp_path))):
            await service._seed_next_run()
        # About four days away (a week after the last backup), not seven or more.
        assert timedelta(days=3) < service._next_run - datetime.now(timezone.utc) < timedelta(days=5)
        # The status shows the last backup again after a restart.
        status = service.get_status()
        assert abs(datetime.fromisoformat(status["last_backup_at"]) - last) < timedelta(seconds=1)
        assert status["last_status"] == "success"

    @pytest.mark.asyncio
    async def test_a_legacy_named_backup_counts_too(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TZ", "UTC")
        legacy = "bambuddy-backup-20260412-030100.zip"
        self._backup_file(tmp_path, datetime.now(timezone.utc) - timedelta(days=3), legacy)
        service = LocalBackupService()
        with patch.object(service, "_load_settings", AsyncMock(return_value=self._settings(tmp_path))):
            await service._seed_next_run()
        assert timedelta(days=3) < service._next_run - datetime.now(timezone.utc) < timedelta(days=5)

    @pytest.mark.asyncio
    async def test_a_half_written_backup_is_not_the_last_backup(self, tmp_path, monkeypatch):
        # A backup gets its name only once it is whole (db_portable._staged_output, the
        # writer create_backup_zip uses); while it is written, or left by a crash, its
        # staging file must not move the schedule.
        from backend.app.core.db_portable import _staged_output

        monkeypatch.setenv("TZ", "UTC")
        service = LocalBackupService()
        with _staged_output(tmp_path / "bamdude-backup-20260412-030100.zip") as staging:
            staging.write_bytes(b"half a zip")
            with patch.object(service, "_load_settings", AsyncMock(return_value=self._settings(tmp_path))):
                await service._seed_next_run()
            assert staging.exists() and staging.parent == tmp_path
        assert service._next_run - datetime.now(timezone.utc) <= timedelta(days=1)
        assert service.get_status()["last_backup_at"] is None

    def test_a_backup_gone_since_the_listing_does_not_hide_the_others(self, tmp_path, monkeypatch):
        from pathlib import Path

        older = datetime.now(timezone.utc) - timedelta(days=2)
        self._backup_file(tmp_path, older)
        self._backup_file(tmp_path, datetime.now(timezone.utc), "bamdude-backup-20260414-030100.zip")
        real_stat = Path.stat

        def stat(self, *args, **kwargs):
            if self.name == "bamdude-backup-20260414-030100.zip":
                raise FileNotFoundError(self)  # pruned or deleted between the listing and the stat
            return real_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)
        newest = LocalBackupService()._newest_backup_at(str(tmp_path))
        assert newest is not None and abs(newest - older) < timedelta(seconds=1)

    @pytest.mark.asyncio
    async def test_a_missing_backup_folder_plans_the_next_time(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TZ", "UTC")
        service = LocalBackupService()
        settings = {**self._settings(tmp_path), "path": str(tmp_path / "not-yet")}
        with patch.object(service, "_load_settings", AsyncMock(return_value=settings)):
            await service._seed_next_run()
        assert service._next_run - datetime.now(timezone.utc) <= timedelta(days=1)

    @pytest.mark.asyncio
    async def test_changing_the_schedule_plans_again(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TZ", "UTC")
        self._backup_file(tmp_path, datetime.now(timezone.utc) - timedelta(days=3))
        service = LocalBackupService()
        load = AsyncMock(return_value=self._settings(tmp_path))
        with patch.object(service, "_load_settings", load):
            await service._seed_next_run()
            weekly = service._next_run
            # Switched to daily: overdue now, so the next 03:00, not the weekly date.
            load.return_value = self._settings(tmp_path, schedule="daily")
            await service._check_scheduled_backup()
        assert service._next_run < weekly
        assert service._next_run - datetime.now(timezone.utc) <= timedelta(days=1)

    @pytest.mark.asyncio
    async def test_run_now_moves_the_next_run(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TZ", "UTC")
        self._backup_file(tmp_path, datetime.now(timezone.utc) - timedelta(days=5))
        service = LocalBackupService()
        settings = self._settings(tmp_path)
        with patch.object(service, "_load_settings", AsyncMock(return_value=settings)):
            await service._seed_next_run()
        before = service._next_run

        async def fake_zip(output_path):
            out = output_path / "bamdude-backup-20260412-120000.zip"
            out.write_bytes(b"zip")
            return out, out.name

        with patch("backend.app.api.routes.settings.create_backup_zip", side_effect=fake_zip):
            result = await service.run_backup(settings)
        assert result["success"] is True
        # A week after this backup, not two days after the one before it.
        assert service._next_run > before
        assert service._next_run - datetime.now(timezone.utc) > timedelta(days=6)


class TestStartDoesNotWaitOnTheBackupFolder:
    """Review r1 F1: the server's start awaits start_scheduler(); the backup folder may be a share that hangs."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enabled", [True, False])
    async def test_start_returns_while_the_folder_hangs(self, tmp_path, monkeypatch, enabled):
        import asyncio
        import threading

        monkeypatch.setenv("TZ", "UTC")
        f = tmp_path / "bamdude-backup-20260412-030100.zip"
        f.write_bytes(b"zip")
        settings = {"enabled": enabled, "schedule": "weekly", "time": "03:00", "retention": 5, "path": str(tmp_path)}
        service = LocalBackupService()
        release = threading.Event()
        read = service._newest_backup_at

        def hung_share(path_setting):
            release.wait(30)  # the NAS does not answer
            return read(path_setting)

        with (
            patch.object(service, "_load_settings", AsyncMock(return_value=settings)),
            patch.object(service, "_newest_backup_at", side_effect=hung_share),
        ):
            try:
                await asyncio.wait_for(service.start_scheduler(), timeout=2)
                # The start came back; the plan is still waiting on the folder.
                assert service.get_status()["last_backup_at"] is None
                release.set()
                for _ in range(200):
                    seeded = service._next_run is not None if enabled else service.get_status()["last_backup_at"]
                    if seeded:
                        break
                    await asyncio.sleep(0.01)
                # Once the folder answers, the scheduler's own task plans as before.
                assert service.get_status()["last_status"] == "success"
                assert (service._next_run is not None) is enabled
            finally:
                release.set()
                service.stop_scheduler()

    @pytest.mark.asyncio
    async def test_a_hung_folder_read_does_not_hold_the_exit(self, tmp_path, monkeypatch):
        # Review r2 F3: a read stuck on the share outlives the scheduler's stop. On the
        # loop's default executor the process would join it on exit and wait for the
        # share; on a daemon thread of its own it is never waited for.
        import asyncio
        import threading

        settings = {"enabled": True, "schedule": "daily", "time": "03:00", "retention": 5, "path": str(tmp_path)}
        service = LocalBackupService()
        reading, release = threading.Event(), threading.Event()
        readers: list[threading.Thread] = []

        def hung_share(path_setting):
            readers.append(threading.current_thread())
            reading.set()
            release.wait(30)  # the NAS does not answer
            return None

        with (
            patch.object(service, "_load_settings", AsyncMock(return_value=settings)),
            patch.object(service, "_newest_backup_at", side_effect=hung_share),
        ):
            try:
                await service.start_scheduler()
                task = service._scheduler_task
                assert await asyncio.to_thread(reading.wait, 5)
                service.stop_scheduler()
                await asyncio.gather(task, return_exceptions=True)
                assert task.cancelled()
                # The read is still stuck, and nothing will wait for it at exit.
                assert readers[0].is_alive() and readers[0].daemon
            finally:
                release.set()
                service.stop_scheduler()
        readers[0].join(5)
        # Its late answer lands nowhere: the stopped scheduler planned nothing.
        await asyncio.sleep(0.05)
        assert service._next_run is None and service._planned_for is None

    @pytest.mark.asyncio
    async def test_of_two_overlapping_plans_the_later_one_stands(self, tmp_path, monkeypatch):
        # Review r2 P3: the first plan waits on a slow folder; a Run Now writes a backup
        # and plans again. The first read, begun before that backup, comes back last and
        # must not put the next run back to before it.
        import asyncio
        import threading

        monkeypatch.setenv("TZ", "UTC")
        now = datetime.now(timezone.utc)
        settings = {"enabled": True, "schedule": "weekly", "time": "03:00", "retention": 5, "path": str(tmp_path)}
        service = LocalBackupService()
        reading, release = threading.Event(), threading.Event()
        answers = iter([("slow", now - timedelta(days=5)), ("fast", now)])

        def folder(path_setting):
            which, newest = next(answers)
            if which == "slow":
                reading.set()
                release.wait(30)  # the share is slow to answer
            return newest

        with patch.object(service, "_newest_backup_at", side_effect=folder):
            first = asyncio.create_task(service._plan(settings))
            assert await asyncio.to_thread(reading.wait, 5)
            await service._plan(settings)  # Run Now's plan, after its backup
            after_run_now = service._next_run
            release.set()
            await first
        assert service._next_run == after_run_now
        assert service._next_run - now > timedelta(days=6)


class TestFolderWork:
    """Review r3 note: the folder work's answer may come back after nobody waits for it."""

    @staticmethod
    def _slow_read():
        import threading

        release, readers = threading.Event(), []

        def read():
            readers.append(threading.current_thread())
            release.wait(10)  # the share answers late
            return "late"

        return read, release, readers

    @staticmethod
    async def _start_then_cancel(read, readers):
        import asyncio

        from backend.app.services.local_backup import folder_work

        task = asyncio.create_task(folder_work(read))
        while not readers:
            await asyncio.sleep(0.01)
        task.cancel()  # the scheduler stopped
        await asyncio.gather(task, return_exceptions=True)

    def test_an_answer_after_the_plan_was_cancelled_lands_nowhere(self):
        import asyncio

        read, release, readers = self._slow_read()
        loop_errors = []

        async def scenario():
            asyncio.get_running_loop().set_exception_handler(lambda _loop, context: loop_errors.append(context))
            await self._start_then_cancel(read, readers)
            release.set()
            readers[0].join(5)
            await asyncio.sleep(0.05)  # the late answer's callback runs on the loop

        asyncio.run(scenario())
        assert loop_errors == []

    def test_an_answer_after_the_loop_closed_lands_nowhere(self, monkeypatch):
        import asyncio
        import threading

        read, release, readers = self._slow_read()
        thread_errors = []
        monkeypatch.setattr(threading, "excepthook", lambda args: thread_errors.append(args.exc_value))
        asyncio.run(self._start_then_cancel(read, readers))  # the loop is closed when this returns
        release.set()
        readers[0].join(5)
        assert not readers[0].is_alive()
        assert thread_errors == []


class TestTheBackupFolderIsTouchedOffTheLoop:
    """Audit 1.4.0 C53: the backup folder may be a share that does not answer. Every touch of it runs on a
    thread of its own; on the event loop one stuck call froze the whole server."""

    NAME = "bamdude-backup-20260412-000001.zip"

    @pytest.mark.asyncio
    async def test_a_run_makes_the_folder_and_prunes_off_the_loop(self, tmp_path, monkeypatch):
        import threading
        from pathlib import Path

        service = LocalBackupService()
        backup_dir = tmp_path / "nas"
        seen: dict[str, threading.Thread] = {}
        real_mkdir, real_prune = Path.mkdir, service._prune_backups

        def mkdir(self, *args, **kwargs):
            if self == backup_dir:
                seen["mkdir"] = threading.current_thread()
            return real_mkdir(self, *args, **kwargs)

        def prune(folder, retention):
            seen["prune"] = threading.current_thread()
            return real_prune(folder, retention)

        async def create_backup_zip(output_path=None):
            (output_path / self.NAME).write_bytes(b"zip")
            return output_path / self.NAME, self.NAME

        monkeypatch.setattr(Path, "mkdir", mkdir)
        monkeypatch.setattr(service, "_prune_backups", prune)
        monkeypatch.setattr("backend.app.api.routes.settings.create_backup_zip", create_backup_zip)
        result = await service.run_backup({"path": str(backup_dir), "retention": 5})
        assert result["success"] is True
        assert set(seen) == {"mkdir", "prune"}
        assert threading.current_thread() not in seen.values()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("blocking", "off_loop"), [("list_backups", "list_backups_off_loop"), ("check_path", "check_path_off_loop")]
    )
    async def test_one_read_of_a_kind_per_folder_at_a_time(self, tmp_path, blocking, off_loop):
        """The listing (the card asks every 30 seconds) and the path probe (whenever the card is opened) each hold
        one thread of their own per folder, however often they are asked while the share does not answer."""
        import asyncio
        import threading

        service = LocalBackupService()
        release, readers = threading.Event(), []

        def hung_share(path_setting):
            readers.append(threading.current_thread())
            release.wait(10)  # the NAS answers late
            return [{"filename": self.NAME}]

        ask = getattr(service, off_loop)
        with patch.object(service, blocking, side_effect=hung_share):
            first = asyncio.create_task(ask(str(tmp_path)))
            second = asyncio.create_task(ask(str(tmp_path)))
            while not readers:
                await asyncio.sleep(0.01)
            first.cancel()  # its request went away: the others still wait for the same read
            await asyncio.gather(first, return_exceptions=True)
            third = asyncio.create_task(ask(str(tmp_path)))
            await asyncio.sleep(0.05)
            assert len(readers) == 1 and readers[0] is not threading.current_thread()
            release.set()
            assert await second == [{"filename": self.NAME}]
            assert await third == [{"filename": self.NAME}]
        # Once it has answered, the next ask reads the folder again.
        with patch.object(service, blocking, return_value=[]) as again:
            assert await ask(str(tmp_path)) == []
            again.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_listing_under_way_does_not_answer_a_probe(self, tmp_path):
        import asyncio
        import threading

        service = LocalBackupService()
        release, readers = threading.Event(), []

        def hung_listing(path_setting):
            readers.append(threading.current_thread())
            release.wait(10)
            return []

        with (
            patch.object(service, "list_backups", side_effect=hung_listing),
            patch.object(service, "check_path", return_value={"ok": True}) as probe,
        ):
            listing = asyncio.create_task(service.list_backups_off_loop(str(tmp_path)))
            while not readers:
                await asyncio.sleep(0.01)
            assert await service.check_path_off_loop(str(tmp_path)) == {"ok": True}
            probe.assert_called_once_with(str(tmp_path))
            release.set()
            assert await listing == []

    @pytest.fixture
    def routes(self, tmp_path, monkeypatch):
        from backend.app.api.routes import local_backup as routes
        from backend.app.services.local_backup import local_backup_service

        settings = {"enabled": False, "schedule": "daily", "time": "03:00", "retention": 5, "path": str(tmp_path)}
        monkeypatch.setattr(local_backup_service, "_load_settings", AsyncMock(return_value=settings))
        (tmp_path / self.NAME).write_bytes(b"PK-zip")
        return routes

    @pytest.mark.asyncio
    async def test_the_routes_list_download_and_delete_off_the_loop(self, routes, tmp_path, monkeypatch):
        import threading

        from backend.app.services.local_backup import local_backup_service

        threads: list[threading.Thread] = []
        for method in ("list_backups", "resolve_backup_file", "delete_backup"):
            real = getattr(local_backup_service, method)

            def spy(*args, _real=real, **kwargs):
                threads.append(threading.current_thread())
                return _real(*args, **kwargs)

            monkeypatch.setattr(local_backup_service, method, spy)
        listed = await routes.list_backups(_=None)
        assert [b["filename"] for b in listed] == [self.NAME]
        response = await routes.download_backup(filename=self.NAME, _=None)
        assert response.path == tmp_path / self.NAME
        assert (await routes.delete_backup(filename=self.NAME, _=None))["success"] is True
        assert not (tmp_path / self.NAME).exists()
        assert len(threads) == 3
        assert threading.current_thread() not in threads

    @pytest.mark.asyncio
    async def test_the_path_check_probes_off_the_loop_and_off_the_pool(self, routes, tmp_path, monkeypatch):
        """Audit 1.4.0 C53 review r1: the probe ran on the shared thread pool, which every probe of a share that
        does not answer would hold a thread of."""
        import asyncio
        import threading

        from backend.app.services.local_backup import local_backup_service

        threads: list[threading.Thread] = []

        def probe(path_setting):
            threads.append(threading.current_thread())
            return {"ok": True, "path": path_setting}

        def pool(*_args, **_kwargs):
            raise AssertionError("the probe went to the shared thread pool")

        monkeypatch.setattr(local_backup_service, "check_path", probe)
        monkeypatch.setattr(asyncio, "to_thread", pool)
        assert await routes.check_path(_=None) == {"ok": True, "path": str(tmp_path)}
        assert len(threads) == 1 and threads[0].name == "local-backup-folder"

    @pytest.mark.asyncio
    async def test_a_failure_detail_is_translated_at_the_boundary(self, routes, monkeypatch):
        """Audit 1.4.0 C53: the backup card shows why a backup failed. One of our own sentences (the strict copy's)
        goes out in the system language, by the same catalog as a refusal; an OS error's text as it is."""
        from types import SimpleNamespace

        from backend.app import i18n
        from backend.app.services.local_backup import local_backup_service

        ours = {
            "code": "backup_failed",
            "detail": "Source directory changed while copying: /data/archive",
            "path": None,
        }
        os_error = {"code": "sandboxed", "detail": "[Errno 30] Read-only file system: '/mnt/nas'", "path": "/mnt/nas"}
        monkeypatch.setattr(i18n, "_current_language", "uk")
        monkeypatch.setattr(local_backup_service, "_last_failure", ours)
        status = await routes.get_status(current_user=SimpleNamespace(is_admin=True))
        assert status["last_failure"] == {**ours, "detail": "Тека-джерело змінилася під час копіювання: /data/archive"}
        assert local_backup_service.get_status()["last_failure"] == ours  # what is kept stays English
        monkeypatch.setattr(local_backup_service, "_last_failure", os_error)
        assert (await routes.get_status(current_user=SimpleNamespace(is_admin=True)))["last_failure"] == os_error
        # A non-admin view carries no reason at all: it names the folder (G01 A).
        assert "last_failure" not in await routes.get_status(current_user=SimpleNamespace(is_admin=False))

        run = AsyncMock(return_value={"success": False, "message": "Backup failed: x", "failure": ours})
        monkeypatch.setattr(local_backup_service, "run_backup", run)
        answered = await routes.trigger_backup(_=None)
        assert answered["failure"]["detail"] == "Тека-джерело змінилася під час копіювання: /data/archive"
        assert answered["message"] == "Backup failed: x"

    @pytest.mark.asyncio
    async def test_a_refused_delete_is_raised_for_the_boundary(self, routes, tmp_path, monkeypatch):
        from pathlib import Path

        from fastapi import HTTPException

        refused = {}
        for filename in ("bamdude-backup-20200101-000000.zip", "..%2Fsecret.zip", "notes.txt"):
            with pytest.raises(HTTPException) as caught:
                await routes.delete_backup(filename=filename, _=None)
            refused[filename] = (caught.value.status_code, caught.value.detail)
        (tmp_path / "notes.txt").write_text("x")
        with pytest.raises(HTTPException) as caught:
            await routes.delete_backup(filename="notes.txt", _=None)
        refused["notes.txt (there)"] = (caught.value.status_code, caught.value.detail)

        def locked(self, *args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(Path, "unlink", locked)
        with pytest.raises(HTTPException) as caught:
            await routes.delete_backup(filename=self.NAME, _=None)
        assert refused == {
            "bamdude-backup-20200101-000000.zip": (404, "Backup not found"),
            "..%2Fsecret.zip": (400, "Not a backup file"),
            "notes.txt": (404, "Backup not found"),
            "notes.txt (there)": (400, "Not a backup file"),
        }
        assert (caught.value.status_code, caught.value.detail) == (
            500,
            "Could not delete the backup: [Errno 13] Permission denied",
        )

    @pytest.mark.asyncio
    async def test_a_folder_that_answers_with_an_error_is_a_refusal_not_a_bare_500(self, routes, monkeypatch):
        """Audit 1.4.0 C53 review r3 (L1): no permission or a share's I/O error is a refusal the boundary words,
        with the error's own text, never Starlette's plain-text 500 the card shows as "HTTP 500"."""
        import errno
        from pathlib import Path

        from fastapi import HTTPException

        from backend.app.services.local_backup import local_backup_service

        def eio(*_args, **_kwargs):
            raise OSError(errno.EIO, "Input/output error")

        eio_text = "[Errno 5] Input/output error"
        refused = {}
        monkeypatch.setattr(local_backup_service, "resolve_backup_file", eio)
        monkeypatch.setattr(local_backup_service, "delete_backup", eio)
        for name, call in (
            ("download", routes.download_backup(filename=self.NAME, _=None)),
            ("restore", routes.restore_backup(filename=self.NAME, _=None, request=None, confirmation=None)),
            ("delete", routes.delete_backup(filename=self.NAME, _=None)),
        ):
            with pytest.raises(HTTPException) as caught:
                await call
            refused[name] = (caught.value.status_code, caught.value.detail)
        assert refused == dict.fromkeys(
            ("download", "restore", "delete"), (500, f"Could not read the backup folder: {eio_text}")
        )

    @pytest.mark.asyncio
    async def test_a_backup_the_service_may_not_read_is_refused_with_its_error(self, routes, monkeypatch):
        """Listed, since the listing needs only the folder, but another user's 0600 file: its open is refused."""
        import errno
        from pathlib import Path

        from fastapi import HTTPException

        real_open = Path.open

        def no_permission(self, *args, **kwargs):
            if self.name == TestTheBackupFolderIsTouchedOffTheLoop.NAME:
                raise PermissionError(errno.EACCES, "Permission denied")
            return real_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", no_permission)
        with pytest.raises(HTTPException) as caught:
            await routes.restore_backup(filename=self.NAME, _=None, request=None, confirmation=None)
        assert (caught.value.status_code, caught.value.detail) == (
            500,
            "Could not read the backup: [Errno 13] Permission denied",
        )

    @pytest.mark.asyncio
    async def test_a_download_of_a_backup_not_there_is_refused_as_not_found(self, routes):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as refused:
            await routes.download_backup(filename="bamdude-backup-20200101-000000.zip", _=None)
        assert (refused.value.status_code, refused.value.detail) == (404, "Backup not found")

    @pytest.mark.asyncio
    async def test_a_restore_reads_the_zip_from_its_file(self, routes, tmp_path, monkeypatch):
        import io
        from contextlib import asynccontextmanager
        from pathlib import Path

        seen = {}

        async def settings_restore(file, db, request, accept_calibration_residual, calibration_receipt):
            await file.seek(0)
            seen["stream"], seen["head"] = file.file, file.file.read(2)
            seen["open_meanwhile"] = not file.file.closed
            return {"success": True}

        @asynccontextmanager
        async def no_session():
            yield None

        def whole_into_memory(self):
            raise AssertionError(f"read whole into memory: {self}")

        monkeypatch.setattr("backend.app.api.routes.settings.restore_backup", settings_restore)
        monkeypatch.setattr("backend.app.core.database.async_session", no_session)
        monkeypatch.setattr(Path, "read_bytes", whole_into_memory)
        result = await routes.restore_backup(filename=self.NAME, _=None, request=None, confirmation=None)
        assert result == {"success": True}
        assert not isinstance(seen["stream"], io.BytesIO)
        assert Path(seen["stream"].name) == tmp_path / self.NAME
        assert seen["head"] == b"PK" and seen["open_meanwhile"]
        assert seen["stream"].closed  # the route closes its file once the restore is over

    @pytest.mark.asyncio
    async def test_a_restore_of_a_backup_gone_meanwhile_is_not_found(self, routes, tmp_path, monkeypatch):
        from fastapi import HTTPException

        from backend.app.services.local_backup import local_backup_service

        monkeypatch.setattr(local_backup_service, "resolve_backup_file", lambda *_: tmp_path / "gone.zip")
        # Raised, not a body of its own: the boundary answers it in the system language (review r1).
        with pytest.raises(HTTPException) as refused:
            await routes.restore_backup(filename=self.NAME, _=None, request=None, confirmation=None)
        assert (refused.value.status_code, refused.value.detail) == (404, "Backup not found")
