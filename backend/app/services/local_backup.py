"""Scheduled local backup service (upstream Bambuddy #884).

Creates ZIP snapshots of the full BamDude data (database + data directories)
on a configurable schedule with retention management.
"""

import asyncio
import logging
import os
import threading
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from backend.app.core.config import settings as app_settings
from backend.app.core.database import async_session
from backend.app.models.settings import Settings
from backend.app.services.backup_files import BackupBusyError
from backend.app.services.backup_path import classify_backup_dir_error, probe_backup_dir

logger = logging.getLogger(__name__)


def _error_is_about(exc: OSError, backup_dir: Path) -> bool:
    """Whether ``exc`` concerns the backup directory rather than something else.

    ``create_backup_zip`` also reads the MFA encryption key and writes into a
    temp dir; an OSError from those is a different problem and must not be
    reported as "your backup path is unwritable". An OSError with no filename
    (rare, but ``mkdir`` on some platforms) is attributed to the directory.
    """
    filename = getattr(exc, "filename", None)
    if not filename:
        return True
    try:
        return Path(filename).resolve() == backup_dir.resolve() or Path(filename).resolve().is_relative_to(
            backup_dir.resolve()
        )
    except (OSError, ValueError):
        return False


def _local_zone() -> tzinfo:
    """Resolve the local timezone for scheduled-backup HH:MM interpretation.

    Uses the container's ``TZ`` env var (the same value the support package
    surfaces); falls back to UTC when unset or unrecognised so a missing TZ
    keeps the legacy behaviour rather than crashing. See #1602 follow-up.

    Returns stdlib ``timezone.utc`` as the fallback (not ``ZoneInfo("UTC")``)
    so a host with no IANA tz database available — Windows without the
    ``tzdata`` wheel — still resolves UTC instead of raising. On production
    Linux/Docker with ``TZ`` set, a real ``ZoneInfo`` is returned as upstream.
    """
    tz_name = os.environ.get("TZ", "").strip()
    if not tz_name:
        return timezone.utc
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ModuleNotFoundError, KeyError):
        logger.warning("Unrecognised or unavailable TZ env value %r, scheduling in UTC", tz_name)
        return timezone.utc


SCHEDULE_INTERVALS = {
    "hourly": 3600,
    "daily": 86400,
    "weekly": 604800,
}

# Backup filename pattern (BamDude rebrand from upstream `bambuddy-backup-*.zip`).
# `delete_backup` and `list_backups` also accept the legacy upstream prefix so
# pre-existing manual backups stay visible/manageable after upgrade.
_NEW_PREFIX = "bamdude-backup-"
_LEGACY_PREFIX = "bambuddy-backup-"


def _is_backup_filename(name: str) -> bool:
    return (name.startswith(_NEW_PREFIX) or name.startswith(_LEGACY_PREFIX)) and name.endswith(".zip")


def _is_backup_fragment(name: str) -> bool:
    """A backup ZIP still being written, or left half-written by a crash: ``db_portable._staged_output`` writes
    ``.<backup name>.XXXX.tmp`` beside the backup and renames it only once it is whole."""
    return name.startswith("." + _NEW_PREFIX) and name.endswith(".tmp")


def _default_backup_dir() -> Path:
    return app_settings.base_dir / "backups"


def _settle(done: asyncio.Future, result, error: BaseException | None) -> None:
    if done.done():
        return  # the plan that waited was cancelled: the scheduler stopped
    if error is not None:
        done.set_exception(error)
    else:
        done.set_result(result)


def _start_folder_work(work, *args, **kwargs) -> asyncio.Future:
    """Start blocking work on the backup folder on a daemon thread of its own; the future settles with its result.

    The folder can be a share that does not answer (a NAS that is off), and a
    call stuck in the kernel there does not come back. On the event loop it
    would freeze the whole server; on the loop's default executor
    (``asyncio.to_thread``) it would hold the process's exit, which joins those
    threads: every stop would wait for the share, then for the supervisor's
    kill. A daemon thread is never waited for (``version_lag`` reads a share
    the same way).
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future = loop.create_future()

    def run() -> None:
        result, error = None, None
        try:
            result = work(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 — handed to whoever waits
            error = exc
        try:
            loop.call_soon_threadsafe(_settle, done, result, error)
        except RuntimeError:
            pass  # the loop is gone: nobody waits any more

    threading.Thread(target=run, name="local-backup-folder", daemon=True).start()
    return done


async def folder_work(work, *args, **kwargs):
    """Run blocking work on the backup folder (list, read, write, delete) off the event loop, on a daemon thread
    of its own (``_start_folder_work``). Every touch of the folder goes through here."""
    return await _start_folder_work(work, *args, **kwargs)


# The failure code of a backup that failed for any reason but its folder (whose diagnosis codes are
# ``backup_path``'s, the ones the path check answers with).
BACKUP_FAILED = "backup_failed"


def _failure(code: str, detail: str, path: str | None = None) -> dict:
    """Why a local backup failed, for the backup card to say in its language: a ``code`` it translates (a folder
    diagnosis, or ``BACKUP_FAILED``), the error's own ``detail`` and the folder's ``path`` when the folder was the
    reason. ``message`` beside it stays the English sentence the log and API clients read."""
    return {"code": code, "detail": detail, "path": path}


def _retrieve(future: asyncio.Future) -> None:
    if not future.cancelled():
        future.exception()  # an error nobody waited for is not "never retrieved"


class LocalBackupService:
    """Manages scheduled local backup snapshots with retention."""

    def __init__(self):
        self._scheduler_task: asyncio.Task | None = None
        self._check_interval = 60
        self._running: bool = False
        self._last_backup_at: str | None = None
        self._last_status: str | None = None
        self._last_message: str | None = None
        # Why the last backup failed, for the card to say in its language: see ``_failure``.
        self._last_failure: dict | None = None
        self._next_run: datetime | None = None
        # The (schedule, time, folder) _next_run was worked out for: a change re-plans it.
        self._planned_for: tuple[str, str, str] | None = None
        # Plans started so far: of plans that overlap, the one started last stands.
        self._plans_started = 0
        # The folder reads under way, by (what, folder): the backup card lists every 30 s and probes whenever it
        # opens, and a share that does not answer must not gather a stuck thread per ask (``_shared_folder_read``).
        self._folder_reads: dict[tuple[str, str], asyncio.Future] = {}

    async def start_scheduler(self):
        """Start the background scheduler loop."""
        if self._scheduler_task is not None:
            return
        logger.info("Starting local backup scheduler")
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())

    def stop_scheduler(self):
        """Stop the scheduler."""
        if self._scheduler_task:
            self._scheduler_task.cancel()
            self._scheduler_task = None
            logger.info("Stopped local backup scheduler")

    async def _scheduler_loop(self):
        """Main scheduler loop - checks for due backups every minute."""
        # The first plan reads the backup folder, which can be a share that does
        # not answer (a NAS that is off). It runs here, in the scheduler's own
        # task: the server's start awaits start_scheduler() and must not wait on it.
        await self._seed_next_run()
        while True:
            try:
                await asyncio.sleep(self._check_interval)
                await self._check_scheduled_backup()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Error in local backup scheduler: %s", e)
                await asyncio.sleep(60)

    async def _seed_next_run(self):
        """Load settings and plan the first run from the last backup on disk."""
        try:
            settings = await self._load_settings()
            last = await folder_work(self._newest_backup_at, settings["path"])
            if last is not None and self._last_backup_at is None:
                # The status lives in memory; after a restart the newest backup
                # in the folder is the last one that worked (a file gets its
                # backup name only once it is whole: db_portable._staged_output).
                self._last_backup_at = last.isoformat()
                self._last_status = "success"
            if settings.get("enabled"):
                await self._plan(settings)
        except Exception as e:
            logger.debug("Could not seed local backup next_run: %s", e)

    async def _plan(self, settings: dict) -> None:
        """Work out the next run from the settings and the newest backup file.

        Nothing about the schedule is kept across a restart, so the last backup
        is read from the backup folder. Worked out from the start time instead,
        a weekly backup was always a week or more away and never ran on an
        install restarted at least once a week (upstream Bambuddy #3810).
        """
        self._plans_started += 1
        this_plan = self._plans_started
        last = await folder_work(self._newest_backup_at, settings["path"])
        if this_plan != self._plans_started:
            # Another plan started while this one waited on the folder (Run Now's,
            # after its backup was written): it read the folder later and stands.
            return
        self._next_run = self._calculate_next_run(settings["schedule"], settings["time"], last)
        self._planned_for = (settings["schedule"], settings["time"], settings["path"])

    def _newest_backup_at(self, path_setting: str) -> datetime | None:
        """When the newest backup in the backup folder was written, if any. Blocking."""
        try:
            entries = list(self._resolve_backup_dir(path_setting).iterdir())
        except OSError:
            return None
        times = []
        for entry in entries:
            if not _is_backup_filename(entry.name):
                continue
            try:
                times.append(entry.stat().st_mtime)
            except OSError:
                continue  # deleted or unreadable since the listing: the others still count
        return datetime.fromtimestamp(max(times), tz=timezone.utc) if times else None

    async def _load_settings(self) -> dict:
        """Read local backup settings from the DB."""
        async with async_session() as db:
            keys = [
                "local_backup_enabled",
                "local_backup_schedule",
                "local_backup_time",
                "local_backup_retention",
                "local_backup_path",
            ]
            result = await db.execute(select(Settings).where(Settings.key.in_(keys)))
            rows = {r.key: r.value for r in result.scalars().all()}
        return {
            "enabled": rows.get("local_backup_enabled", "false").lower() == "true",
            "schedule": rows.get("local_backup_schedule", "daily"),
            "time": rows.get("local_backup_time", "03:00"),
            "retention": int(rows.get("local_backup_retention", "5")),
            "path": rows.get("local_backup_path", ""),
        }

    async def _check_scheduled_backup(self):
        """Check if a scheduled backup is due and run it."""
        settings = await self._load_settings()
        if not settings["enabled"]:
            self._next_run = None
            return

        now = datetime.now(timezone.utc)

        # Nothing planned yet, or the schedule, time or folder was changed.
        if self._next_run is None or self._planned_for != (settings["schedule"], settings["time"], settings["path"]):
            await self._plan(settings)
            return

        if self._next_run <= now:
            logger.info("Running scheduled local backup")
            result = await self.run_backup(settings)
            if result.get("busy"):
                # Keep the overdue slot; the service loop checks once per60s.
                return
            await self._plan(settings)

    def _calculate_next_run(
        self, schedule_type: str, time_str: str = "03:00", last_backup: datetime | None = None
    ) -> datetime:
        """Calculate the next scheduled run time.

        For hourly: a full hour (timezone-agnostic).
        For daily/weekly: an occurrence of the configured HH:MM, interpreted
        in the container's local timezone (TZ env var, UTC fallback). Returns
        a UTC-aware datetime for storage / comparison against ``now``.

        Without a previous backup it is the next such time. After one, it is
        the first such time once an interval (hour, day, week) has passed since
        it, less some slack so a backup that took a few minutes, or a manual one
        earlier in the day, does not push the next one a whole interval out. A
        backup already overdue runs at the next such time.
        """
        now_utc = datetime.now(timezone.utc)
        earliest = now_utc
        if last_backup is not None:
            interval = timedelta(seconds=SCHEDULE_INTERVALS.get(schedule_type, SCHEDULE_INTERVALS["daily"]))
            # Hourly: the full hour after the last backup, however long it took
            # (the file is dated when it is finished). Daily and weekly: half a
            # day early is still on time.
            slack = interval - timedelta(minutes=1) if schedule_type == "hourly" else timedelta(hours=12)
            # A file dated in the future (a clock ahead, a copied file) must not
            # hold the schedule off until then.
            earliest = max(now_utc, min(last_backup, now_utc) + interval - slack)

        if schedule_type == "hourly":
            return earliest.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

        # Parse HH:MM time
        try:
            parts = time_str.strip().split(":")
            hour = int(parts[0])
            minute = int(parts[1]) if len(parts) > 1 else 0
        except (ValueError, IndexError):
            hour, minute = 3, 0

        local_tz = _local_zone()
        now_local = earliest.astimezone(local_tz)
        # Next occurrence of HH:MM local time after ``earliest``, that day or the next.
        # ``fold=0`` resolves the ambiguous wall-clock window at DST fall-back
        # to the earlier instance (consistent with cron's behaviour). On the
        # spring-forward gap the synthesized local time normalises to the next
        # valid instant when converted to UTC.
        next_local = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
        if next_local <= now_local:
            next_local += timedelta(days=1)

        return next_local.astimezone(timezone.utc)

    def _resolve_backup_dir(self, path_setting: str) -> Path:
        """Resolve the backup output directory from settings."""
        if path_setting.strip():
            return Path(path_setting.strip())
        return _default_backup_dir()

    def check_path(self, path_setting: str) -> dict:
        """Probe the configured output directory with a real write.

        Called when the path is saved and when the backup card is opened, so a
        directory the service cannot write to is caught there and then instead
        of at 03:00 for a week (#2544). Blocking: on the event loop use
        ``check_path_off_loop``.
        """
        return probe_backup_dir(self._resolve_backup_dir(path_setting))

    async def run_backup(self, settings: dict | None = None) -> dict:
        """Run a backup now. Returns {success, message, filename}."""
        if self._running:
            # Busy, like the backup lock's refusal below: the card says so in its language, the scheduler keeps
            # the slot.
            return {"success": False, "message": "Backup already in progress", "busy": True}

        self._running = True
        try:
            if settings is None:
                settings = await self._load_settings()

            backup_dir = self._resolve_backup_dir(settings["path"])

            try:
                await folder_work(backup_dir.mkdir, parents=True, exist_ok=True)

                from backend.app.api.routes.settings import create_backup_zip

                zip_path, filename = await create_backup_zip(output_path=backup_dir)
            except OSError as e:
                # A raw "[Errno 30] Read-only file system" sends people off to
                # check folder permissions, which is exactly where the answer is
                # not — it's our own ProtectSystem=strict unit (#2544). Only
                # errors about the backup directory itself get the diagnosis;
                # anything else (e.g. the MFA-key read inside create_backup_zip)
                # falls through to the generic handler below.
                if not _error_is_about(e, backup_dir):
                    raise
                diagnosis = classify_backup_dir_error(e, backup_dir)
                failure = _failure(diagnosis["code"], diagnosis["detail"], diagnosis["path"])
                self._last_backup_at = datetime.now(timezone.utc).isoformat()
                self._last_status = "failed"
                self._last_message = diagnosis["message"]
                self._last_failure = failure
                logger.error("Local backup failed: %s (%s)", diagnosis["message"], diagnosis["detail"])
                return {"success": False, "message": diagnosis["message"], "diagnosis": diagnosis, "failure": failure}

            retention = max(1, settings["retention"])
            await folder_work(self._prune_backups, backup_dir, retention)

            self._last_backup_at = datetime.now(timezone.utc).isoformat()
            self._last_status = "success"
            self._last_message = filename
            self._last_failure = None
            logger.info("Local backup created: %s", zip_path)
            # A new backup file moves the next run, a Run Now one too (upstream #3810).
            if settings.get("enabled"):
                await self._plan(settings)
            return {"success": True, "message": "Backup created", "filename": filename}

        except BackupBusyError:
            return {"success": False, "message": "A backup or restore is already running", "busy": True}
        except Exception as e:
            failure = _failure(BACKUP_FAILED, str(e))
            self._last_backup_at = datetime.now(timezone.utc).isoformat()
            self._last_status = "failed"
            self._last_message = str(e)
            self._last_failure = failure
            logger.error("Local backup failed: %s", e, exc_info=True)
            return {"success": False, "message": f"Backup failed: {e}", "failure": failure}
        finally:
            self._running = False

    def _prune_backups(self, backup_dir: Path, retention: int):
        """Delete the oldest backups beyond the retention count, and what crashes left half-written. Blocking.

        A half-written ZIP (``_is_backup_fragment``) never gets a backup's name, so nothing else would ever delete
        it. This runs once a backup is written, and only one local backup runs at a time (``_running``); the
        backup download is written elsewhere (a temporary file of the system), so a fragment still here belongs
        to no backup under way (upstream Bambuddy e0c344780).
        """
        backups, fragments = [], []
        for entry in backup_dir.iterdir():
            if _is_backup_fragment(entry.name):
                fragments.append(entry)
            elif _is_backup_filename(entry.name):
                try:
                    backups.append((entry.stat().st_mtime, entry))
                except OSError:
                    continue  # deleted since the listing: nothing to prune
        backups.sort(key=lambda pair: pair[0], reverse=True)
        for old_backup in [entry for _, entry in backups[retention:]]:
            try:
                old_backup.unlink()
                logger.info("Pruned old backup: %s", old_backup.name)
            except OSError as e:
                logger.warning("Could not delete old backup %s: %s", old_backup.name, e)
        for fragment in fragments:
            try:
                fragment.unlink()
                logger.info("Removed a half-written backup: %s", fragment.name)
            except OSError as e:
                logger.warning("Could not delete the half-written backup %s: %s", fragment.name, e)

    def get_status(self) -> dict:
        """Return current scheduler status."""
        return {
            "is_running": self._running,
            "last_backup_at": self._last_backup_at,
            "last_status": self._last_status,
            "last_message": self._last_message,
            "last_failure": self._last_failure,
            "next_run": self._next_run.isoformat() if self._next_run else None,
        }

    def resolve_backup_file(self, path_setting: str, filename: str) -> Path | None:
        """Resolve a backup filename to a full path, with safety checks."""
        if "/" in filename or "\\" in filename or ".." in filename:
            return None
        if not _is_backup_filename(filename):
            return None
        backup_dir = self._resolve_backup_dir(path_setting)
        target = (
            backup_dir / filename
        )  # SEC-PATH-OK: filename is rejected for / \ .. and required to match _is_backup_filename just above the join
        if not target.exists():
            return None
        return target

    def list_backups(self, path_setting: str) -> list[dict]:
        """List backup ZIP files in the backup directory. Blocking: on the event loop use ``list_backups_off_loop``."""
        backup_dir = self._resolve_backup_dir(path_setting)
        if not backup_dir.exists():
            return []

        found = []
        for entry in backup_dir.iterdir():
            if not _is_backup_filename(entry.name):
                continue
            try:
                found.append((entry.name, entry.stat()))
            except OSError:
                continue  # deleted since the listing (a prune, a delete): the others still count
        found.sort(key=lambda pair: pair[1].st_mtime, reverse=True)
        return [
            {
                "filename": name,
                "size": stat.st_size,
                "created_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
            for name, stat in found
        ]

    async def _shared_folder_read(self, what: str, path_setting: str, read):
        """``read(path_setting)`` on the folder's own thread, one of a kind per folder at a time: an ask while one
        is under way waits for that one, so a share that does not answer holds one thread, not one per ask."""
        key = (what, path_setting)
        pending = self._folder_reads.get(key)
        if pending is None or pending.done() or pending.get_loop() is not asyncio.get_running_loop():
            pending = _start_folder_work(read, path_setting)
            pending.add_done_callback(_retrieve)
            self._folder_reads[key] = pending
        # Shielded: a request that goes away takes its wait with it, never the read the others wait for.
        return await asyncio.shield(pending)

    async def list_backups_off_loop(self, path_setting: str) -> list[dict]:
        """``list_backups`` off the loop, one listing per folder at a time (the card asks every 30 seconds)."""
        return await self._shared_folder_read("list", path_setting, self.list_backups)

    async def check_path_off_loop(self, path_setting: str) -> dict:
        """``check_path`` off the loop, one probe per folder at a time (the card probes whenever it is opened)."""
        return await self._shared_folder_read("probe", path_setting, self.check_path)

    def delete_backup(self, path_setting: str, filename: str) -> dict:
        """Delete a specific backup file. Returns {success, message}; a refusal also names its ``reason``
        (``invalid_name``, ``not_found``, ``invalid_file``, ``unlink_failed``) for the route to refuse by."""
        if "/" in filename or "\\" in filename or ".." in filename:
            return {"success": False, "message": "Invalid filename", "reason": "invalid_name"}

        backup_dir = self._resolve_backup_dir(path_setting)
        target = (
            backup_dir / filename
        )  # SEC-PATH-OK: filename is rejected for / \ .. and target.name re-checked against _is_backup_filename just above

        if not target.exists():
            return {"success": False, "message": "Backup not found", "reason": "not_found"}
        if not _is_backup_filename(target.name):
            return {"success": False, "message": "Invalid backup file", "reason": "invalid_file"}

        try:
            target.unlink()
            return {"success": True, "message": "Backup deleted"}
        except OSError as e:
            return {"success": False, "message": f"Could not delete: {e}", "reason": "unlink_failed", "error": str(e)}


local_backup_service = LocalBackupService()
