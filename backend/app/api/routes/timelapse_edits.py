"""The timelapse editor's doors: start an edit, follow it, cancel it; the videos saved beside the original (G10 E).

``POST /archives/{id}/timelapse/process`` no longer waits for ffmpeg. It
answers 202 with a job; the dialog polls the job and may close meanwhile.

⚠️ **The edit's numbers travel in the query string and the music is the request
body itself.** A multipart form is parsed — and its file written to the system
temp directory, whatever its size — before a handler runs, so nothing in a
handler can cap it or choose where it lands. A raw body is read here chunk by
chunk into the job's own directory, every byte counted, after the caller was
authorised and the edit admitted.

⚠️ **The request of before this unit is refused, never reinterpreted.** That
request was a form (multipart, or URL-encoded) whose fields carried the same
names — ``save_mode`` among them. Read as the new request it has no query
parameters at all, so every field would silently take a default: an old client
asking to *save as new* would have its original replaced. A form content type
is answered 415 before anything is read, and the default of ``save_mode`` is the
one that keeps the original (``new``): replacing it is always asked for in words.

Every job door asks three things: the route's permission (``archives:update_all``),
that the job is this very credential's, and — through the live-authority
coordinator's own read — that the caller still holds what the job was made
with on that very archive. A job that is somebody else's, gone, or of an
archive that is no longer that archive is the same 404.
"""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.app.api.routes.media_downloads import _archive_stamp, _capture, _prove_job
from backend.app.core.auth import RequirePermission, require_ownership_permission
from backend.app.core.config import settings
from backend.app.core.permissions import Permission
from backend.app.services import timelapse_editor
from backend.app.services.live_authority import LiveDescriptor
from backend.app.services.media_downloads import JobScope
from backend.app.services.timelapse_editor import EditRefused, timelapse_edit_runtime

logger = logging.getLogger(__name__)

router = APIRouter(tags=["archives"])

_NOT_FOUND = "Edit not found"
_UPDATE = RequirePermission(Permission.ARCHIVES_UPDATE_ALL)
_ARCHIVE_READ = Depends(require_ownership_permission(Permission.ARCHIVES_READ_ALL, Permission.ARCHIVES_READ_OWN))
_ARCHIVE_DELETE = Depends(require_ownership_permission(Permission.ARCHIVES_DELETE_ALL, Permission.ARCHIVES_DELETE_OWN))


def _refusal(exc: EditRefused) -> HTTPException:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return HTTPException(exc.status, {"error": exc.code, "message": exc.message}, headers=headers)


def _descriptor(request: Request, archive) -> LiveDescriptor:
    """What an edit's caller must keep while it runs: the credential and ``archives:update_all`` on this very archive."""
    return LiveDescriptor(
        _capture(request),
        (Permission.ARCHIVES_UPDATE_ALL.value,),
        resource_kind="archive",
        resource_id=archive.id,
        resource_stamp=_archive_stamp(archive),
        # N62 (D5): print history is the printer's — the archive's printer stays in the caller's scope.
        resource_printer_scope=True,
    )


async def _shown_video(db, archive_id: int):
    """The archive, the video it shows (a contained path and that file's identity) and its token — or the 404."""
    import asyncio
    import os
    import stat

    from backend.app.services import archive_listing, archive_media
    from backend.app.services.archive import ArchiveService

    archive = await ArchiveService(db).get_archive(archive_id)
    # A calibration print's row is not an archive entry (``archive_listing``): no video of it to edit.
    if not archive_listing.is_listed(archive) or not (archive.timelapse_path or "").strip():
        raise HTTPException(404, "Timelapse not found")
    path = await asyncio.to_thread(archive_media.contained, settings.base_dir, archive.timelapse_path)

    def look():
        try:
            info = os.stat(path)
        except OSError:
            return None
        return info if stat.S_ISREG(info.st_mode) else None

    info = await asyncio.to_thread(look) if path is not None else None
    if info is None:
        raise HTTPException(404, "Timelapse file not found")
    # Which file the archive shows NOW: the edit is admitted for these bytes and encodes no others.
    identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return archive, path, identity, await archive_media.primary_token(db, archive)


_FORM_TYPES = ("multipart/form-data", "application/x-www-form-urlencoded")


def _refuse_legacy_form(request: Request) -> None:
    """The form this door took before it answered 202 is refused before anything is read (see the module)."""
    content_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if content_type in _FORM_TYPES:
        raise HTTPException(
            415,
            {
                "error": "legacy_request",
                "message": "This request format is no longer accepted: send the edit as query parameters "
                "and the music as the request body",
            },
        )


@router.post("/archives/{archive_id}/timelapse/process", status_code=202, dependencies=[Depends(_refuse_legacy_form)])
async def process_timelapse(
    archive_id: int,
    request: Request,
    trim_start: float = Query(0),
    trim_end: float | None = Query(None),
    speed: float = Query(1.0),
    # The default never destroys anything: a request that does not say how to save keeps the original.
    save_mode: str = Query("new"),
    audio_volume: float = Query(1.0),
    mute: bool = Query(False),
    audio_name: str | None = Query(None, max_length=255, description="The music file's name; its bytes are the body"),
    _=_UPDATE,
):
    """Start an edit of the archive's video: trim, speed, optional music. Answers at once; poll the job."""
    from backend.app.core import database
    from backend.app.services import queue_sources
    from backend.app.services.timelapse_processor import ProbeFailed, TimelapseProcessor

    epoch = queue_sources.current_epoch()
    async with database.async_session() as db:
        archive, source, source_identity, token = await _shown_video(db, archive_id)
        scope = JobScope("archive", archive.id, _descriptor(request, archive))
    declared = request.headers.get("content-length") or ""
    if audio_name and declared.isdigit() and int(declared) > timelapse_editor.AUDIO_LIMIT:
        raise _refusal(EditRefused(413, "audio_too_large", "The music file is too large (100 MB at most)"))
    try:
        processor = TimelapseProcessor(source)
    except RuntimeError:
        raise HTTPException(
            503, {"error": "ffmpeg_missing", "message": "FFmpeg is not installed; videos cannot be edited"}
        ) from None
    try:
        info = await processor.get_info()
    except ProbeFailed:
        raise _refusal(EditRefused(422, "video_unreadable", "The video's length could not be read")) from None
    try:
        edit = timelapse_editor.validated_request(
            trim_start=trim_start,
            trim_end=trim_end,
            speed=speed,
            audio_volume=audio_volume,
            mute=mute,
            save_mode=save_mode,
            duration=info["duration"],
        )
        prefix = "timelapse" if edit.save_mode == timelapse_editor.SAVE_REPLACE else "timelapse-edit"
        # The place is taken here, in one synchronous step with the count; the music is staged after it.
        job = timelapse_edit_runtime.reserve(
            scope,
            archive=archive,
            token=token,
            epoch=epoch,
            source=source,
            info=info,
            request=edit,
            output_name=f"{prefix}-{int(time.time())}-{{job}}.mp4",
            source_identity=source_identity,
        )
    except EditRefused as exc:
        raise _refusal(exc) from None
    job.output_name = job.output_name.format(job=job.job_id[:12])
    try:
        # The place is prepared by the runtime, not by this request: a request cancelled during the
        # copy of the pin stops waiting, the copy does not (Codex E4-R).
        await asyncio.shield(timelapse_edit_runtime.begin_preparation(job))
        if audio_name:
            await timelapse_editor.stage_audio(job, request.stream(), audio_name)
    except EditRefused as exc:
        owner = timelapse_edit_runtime.abandon_soon(job)
        if owner is not None:
            await asyncio.shield(owner)  # the refusal answers once nothing of the job is left
        raise _refusal(exc) from None
    except BaseException:
        # Possibly a cancel: nothing here may await — the owner gives the place back on its own.
        timelapse_edit_runtime.abandon_soon(job)
        raise
    return timelapse_edit_runtime.start(job).status()


async def _own_job(request: Request, archive_id: int, job_id: str):
    job = timelapse_edit_runtime.get(job_id, _capture(request), archive_id)
    if job is None:
        raise HTTPException(404, _NOT_FOUND)
    await _prove_job(request, job)
    return job


@router.get("/archives/{archive_id}/timelapse/edit-jobs")
async def list_timelapse_edit_jobs(archive_id: int, request: Request, _=_UPDATE):
    """The caller's own edits of this archive — what a reopened dialog picks up again."""
    shown = []
    for job in timelapse_edit_runtime.jobs_of(_capture(request), archive_id):
        try:
            await _prove_job(request, job)
        except HTTPException as exc:
            if exc.status_code not in (403, 404):
                raise  # authority that could not be read is not "no edits": the caller is told to ask again
            continue
        shown.append(job.status())
    return {"jobs": shown}


@router.get("/archives/{archive_id}/timelapse/edit-jobs/{job_id}")
async def get_timelapse_edit_job(archive_id: int, job_id: str, request: Request, _=_UPDATE):
    return (await _own_job(request, archive_id, job_id)).status()


@router.delete("/archives/{archive_id}/timelapse/edit-jobs/{job_id}")
async def cancel_timelapse_edit_job(archive_id: int, job_id: str, request: Request, _=_UPDATE):
    """Ask the edit to stop. It reads ``cancelled`` only once its encoder has ended and its files are gone.

    An accepted cancel is honoured — nothing of the edit is published. When the
    publication can no longer be stopped the answer is 409 ``cancel_too_late``,
    never a 200 the result then contradicts.
    """
    job = await _own_job(request, archive_id, job_id)
    if not timelapse_edit_runtime.request_cancel(job):
        raise HTTPException(
            409,
            {"error": "cancel_too_late", "message": "The edited video is already being saved and cannot be cancelled"},
        )
    return job.status()


# -- videos saved beside the original ("save as new") ------------------------------------


@router.get("/archives/{archive_id}/timelapse/variants")
async def list_timelapse_variants(archive_id: int, auth_result=_ARCHIVE_READ):
    """The videos the editor saved beside the one the archive shows."""
    from backend.app.api.routes.media_downloads import _visible_archive, variant_videos
    from backend.app.core import database

    async with database.async_session() as db:
        archive = await _visible_archive(db, archive_id, auth_result)
        videos = await variant_videos(db, archive)
    return {"variants": [{"asset": v["asset"], "name": v["name"], "size": v["size"]} for v in videos]}


@router.delete("/archives/{archive_id}/timelapse/variants/{asset}")
async def delete_timelapse_variant(archive_id: int, asset: str, request: Request, auth_result=_ARCHIVE_DELETE):
    """Remove one saved video. The row goes in the seam's transaction, its file after the commit."""
    from backend.app.api.routes.archives import _announce_media, _media_authority, _refuse_media
    from backend.app.api.routes.media_downloads import _visible_archive
    from backend.app.core import database
    from backend.app.services import archive_media, queue_sources

    authority = await _media_authority(request)
    epoch = queue_sources.current_epoch()
    _user, can_delete_all = auth_result
    async with database.async_session() as db:
        archive = await _visible_archive(db, archive_id, auth_result)
        outcome = await archive_media.remove_variant(
            db,
            archive_id,
            asset_uuid=asset,
            base_dir=settings.base_dir,
            expected_identity=archive.recovery_identity,
            expected_epoch=epoch,
            authority=authority,
            permissions=((Permission.ARCHIVES_DELETE_ALL if can_delete_all else Permission.ARCHIVES_DELETE_OWN).value,),
        )
    if not outcome.ok:
        if outcome.refusal == archive_media.REFUSED_SOURCE_CHANGED:
            raise HTTPException(404, "The video is no longer saved with this archive")
        _refuse_media(outcome.refusal)
    await _announce_media(archive_id)
    return {"status": "deleted"}
