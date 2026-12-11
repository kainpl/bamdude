"""API routes for scheduled local backups (upstream Bambuddy #884)."""

import logging

from fastapi import APIRouter, Body, HTTPException, Path, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend.app.core.auth import RequireAdmin, RequirePermission
from backend.app.core.permissions import Permission
from backend.app.i18n import current_language
from backend.app.i18n.api_errors import translate_sentence
from backend.app.models.user import User
from backend.app.services.local_backup import folder_work, local_backup_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/local-backup", tags=["local-backup"])


def _in_the_system_language(failure: dict | None) -> dict | None:
    """A backup failure as the card shows it: its ``detail`` — an error's own text — is translated when it is one of
    our sentences (the strict copy's, say); an OS error's text goes out as it is. At the boundary, like a refusal."""
    if not failure or not failure.get("detail"):
        return failure
    return {**failure, "detail": translate_sentence(failure["detail"], current_language())}


async def _backup_file(path_setting: str, filename: str):
    """The backup's file in the folder, or the refusal the card shows: 404 when it is not there, 500 with the
    folder's own error when the folder answers with one (no permission, a share's I/O error)."""
    try:
        file_path = await folder_work(local_backup_service.resolve_backup_file, path_setting, filename)
    except OSError as exc:
        raise HTTPException(500, f"Could not read the backup folder: {exc}") from None
    if file_path is None:
        raise HTTPException(404, "Backup not found")
    return file_path


class RestoreConfirmation(BaseModel):
    accept_calibration_residual: bool = False
    calibration_receipt: str | None = None


@router.get("/status")
async def get_status(
    current_user: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """Get local backup scheduler status and configuration."""
    from backend.app.services.local_backup import _local_zone

    settings = await local_backup_service._load_settings()
    status = local_backup_service.get_status()
    if current_user is None or not current_user.is_admin:
        # A scoped status read is not deployment-path/configuration access.
        return {
            "enabled": settings["enabled"],
            "is_running": status.get("is_running", False),
            "last_backup_at": status.get("last_backup_at"),
            "last_status": status.get("last_status"),
        }
    return {
        **status,
        "last_failure": _in_the_system_language(status.get("last_failure")),
        "enabled": settings["enabled"],
        "schedule": settings["schedule"],
        "time": settings["time"],
        "retention": settings["retention"],
        "path": settings["path"],
        "default_path": str(local_backup_service._resolve_backup_dir("")),
        # IANA zone name the HH:MM picker is interpreted in (TZ env, UTC
        # fallback). Frontend renders this next to the time field so users see
        # the same zone the backend will use. #1602 follow-up.
        "timezone": str(_local_zone()),
    }


@router.get("/path-check", dependencies=[RequireAdmin()])
async def check_path(
    _: User | None = RequirePermission(Permission.SETTINGS_BACKUP),
):
    """Check that the configured output directory can actually be written to.

    Writes and removes a probe file. A path the service cannot write to — a NAS
    share outside the systemd unit's ReadWritePaths, say — otherwise only shows
    up as a failed backup hours later (#2544).

    Off the event loop and off the shared thread pool: the probe does real I/O
    and the whole point is that the path may be a network mount, where a
    ``mkdir`` on a stale handle blocks uninterruptibly. Blocking here would stall
    MQTT, websockets and dispatch; a pool thread held by every probe of a share
    that does not answer would stall everything else that runs on the pool.
    """
    settings = await local_backup_service._load_settings()
    return await local_backup_service.check_path_off_loop(settings["path"])


@router.post("/run", dependencies=[RequireAdmin()])
async def trigger_backup(
    _: User | None = RequirePermission(Permission.SETTINGS_BACKUP),
):
    """Trigger a local backup immediately."""
    result = await local_backup_service.run_backup()
    if "failure" in result:
        result = {**result, "failure": _in_the_system_language(result["failure"])}
    return result


@router.get("/backups", dependencies=[RequireAdmin()])
async def list_backups(
    _: User | None = RequirePermission(Permission.SETTINGS_READ),
):
    """List existing backup files.

    Off the event loop, like every touch of the backup folder here: it may be a
    share that does not answer, and the backup card asks every 30 seconds.
    """
    settings = await local_backup_service._load_settings()
    return await local_backup_service.list_backups_off_loop(settings["path"])


@router.get("/backups/{filename}/download", dependencies=[RequireAdmin()])
async def download_backup(
    filename: str = Path(..., description="Backup filename to download"),
    _: User | None = RequirePermission(Permission.SETTINGS_BACKUP),
):
    """Download a specific backup file. FileResponse reads it off the loop itself."""
    settings = await local_backup_service._load_settings()
    file_path = await _backup_file(settings["path"], filename)
    return FileResponse(
        path=file_path,
        filename=filename,
        media_type="application/zip",
    )


@router.post("/backups/{filename}/restore", dependencies=[RequireAdmin()])
async def restore_backup(
    filename: str = Path(..., description="Backup filename to restore"),
    _: User | None = RequirePermission(Permission.SETTINGS_RESTORE),
    request: Request = None,
    confirmation: RestoreConfirmation | None = Body(None),
):
    """Restore from a scheduled backup file on the server.

    The ZIP is read from the file, as an upload is: never whole into memory (a
    farm's backup is gigabytes) and never on the event loop. Opening it is the
    first touch of the folder after the lookup, so a share that does not answer
    holds this request before the restore takes the backup lock.
    """
    from fastapi import UploadFile

    settings = await local_backup_service._load_settings()
    file_path = await _backup_file(settings["path"], filename)

    from backend.app.api.routes.settings import restore_backup as settings_restore_backup
    from backend.app.core.database import async_session

    try:
        stream = await folder_work(file_path.open, "rb")
    except FileNotFoundError:
        raise HTTPException(404, "Backup not found") from None
    except OSError as exc:  # a file the service may not read, a share's I/O error
        raise HTTPException(500, f"Could not read the backup: {exc}") from None
    try:
        # A file object of its own is no in-memory spool: UploadFile seeks it off the loop, and the restore
        # reads it in its own file work.
        upload = UploadFile(filename=filename, file=stream)
        async with async_session() as db:
            return await settings_restore_backup(
                file=upload,
                db=db,
                request=request,
                accept_calibration_residual=confirmation.accept_calibration_residual
                if isinstance(confirmation, RestoreConfirmation)
                else False,
                calibration_receipt=confirmation.calibration_receipt
                if isinstance(confirmation, RestoreConfirmation)
                else None,
            )
    finally:
        await folder_work(stream.close)


@router.delete("/backups/{filename}", dependencies=[RequireAdmin()])
async def delete_backup(
    filename: str = Path(..., description="Backup filename to delete"),
    _: User | None = RequirePermission(Permission.SETTINGS_BACKUP),
):
    """Delete a specific backup file. A refusal is raised, so the card shows it in the system language."""
    settings = await local_backup_service._load_settings()
    try:
        result = await folder_work(local_backup_service.delete_backup, settings["path"], filename)
    except OSError as exc:  # the lookup met the folder's own error
        raise HTTPException(500, f"Could not read the backup folder: {exc}") from None
    reason = result.get("reason")
    if reason == "not_found":
        raise HTTPException(404, "Backup not found")
    if reason in ("invalid_name", "invalid_file"):
        raise HTTPException(400, "Not a backup file")
    if reason == "unlink_failed":
        raise HTTPException(500, f"Could not delete the backup: {result['error']}")
    return result
