"""The slicer connector's HTTP contract (OrcaBamDude spec r2 §7, protocol 1).

API key only, by ``X-API-Key``: a signed-in browser session is not a connector. Every route asks the ordinary
permission gate first (scope flags, the owner's permissions, the key's printer list -- ``core/api_key_scope`` reads
the connector's targets too), then names the key by its immutable ``connector_identity``. Refusals are
``{"error": code, "message": English sentence}``; only the message is translated, the plugin reads the code.
"""

from __future__ import annotations

import errno
import logging
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import (
    APIKeyValidationFailure,
    RequirePermission,
    require_any_permission,
    resolve_api_key_authority,
)
from backend.app.core.config import APP_VERSION
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.i18n import current_language
from backend.app.i18n.api_errors import translate_sentence
from backend.app.models.settings import Settings
from backend.app.schemas import connector as protocol
from backend.app.services import connector_submissions as submissions
from backend.app.services.connector_runtime import MAX_UPLOADS, connector_runtime
from backend.app.services.connector_submissions import ConnectorActor, ConnectorRefusal

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/connector", tags=["connector"])

PLUGIN_MIN_VERSION = "0.1.0"
ENABLED_KEY = "connector_enabled"
MAX_JSON_BODY = 256 * 1024
SUBMIT_WAIT_SECONDS = 10.0
POLL_MIN_SECONDS = 3
STATUS_BATCH_SIZE = 100
FULL_RETENTION_DAYS = 30
DEFAULT_MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_UPLOAD_BYTES_CEILING = 512 * 1024 * 1024
UPLOAD_BYTES_KEY = "connector_max_upload_bytes"
UPLOAD_PERMISSIONS = (Permission.LIBRARY_UPLOAD.value, Permission.LIBRARY_READ_ALL.value)

BODY_TOO_LARGE = "The request body is too large."
INVALID_BODY = "The request body is not a valid connector request."
DISABLED = "The slicer connector is switched off on this server."
OPERATION_NOT_FOUND = submissions.OPERATION_NOT_FOUND
UPLOAD_TOO_LARGE = "The file is larger than this server accepts from the slicer connector."
NOT_A_3MF = "Only a sliced .3mf or .gcode.3mf file can be sent."
NOT_VISIBLE = "The uploaded content is not accessible to this API key."
STORAGE_FULL = "The server has no space left for this file."
UPLOAD_FAILED = "The file could not be stored."
FOLDER_UNAVAILABLE = "folder_unavailable"  # the root instead: the folder is gone, not writable or a read-only share
FOLDER_REFUSED = "folder_refused"  # the root instead: the folder's share refused the file


def _refused(refusal: ConnectorRefusal) -> HTTPException:
    headers = {"Retry-After": "5"} if refusal.status == 429 else None
    return HTTPException(refusal.status, refusal.detail(), headers=headers)


async def _owned(work, *, new_work: bool):
    """A request's storage work, from its proof to its answer's last read, owned by the restore lifecycle."""
    try:
        return await connector_runtime.own_request(work, new_work=new_work)
    except ConnectorRefusal as refusal:
        raise _refused(refusal) from refusal


async def bounded_json_body(request: Request) -> None:
    """Read the body once, never more than the cap, and leave it cached for the gate and the handler."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_JSON_BODY:
        raise HTTPException(413, {"error": "request_too_large", "message": BODY_TOO_LARGE})
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_JSON_BODY:
            raise HTTPException(413, {"error": "request_too_large", "message": BODY_TOO_LARGE})
        chunks.append(chunk)
    request._body = b"".join(chunks)


async def connector_actor(
    request: Request, x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None
) -> ConnectorActor:
    """The key, named by its immutable identity -- resolved once per request (the gate already did)."""
    if not x_api_key:
        raise HTTPException(401, {"error": "invalid_key", "message": submissions.INVALID_KEY})
    try:
        authority = await resolve_api_key_authority(request, x_api_key)
    except APIKeyValidationFailure as exc:
        if exc.reason == "overloaded":
            raise HTTPException(
                503,
                {"error": "temporarily_unavailable", "message": "Authentication temporarily unavailable"},
                headers={"Retry-After": "5"},
            ) from exc
        raise HTTPException(401, {"error": "invalid_key", "message": submissions.INVALID_KEY}) from exc
    key = authority.key
    if not key.connector_identity:
        raise HTTPException(401, {"error": "invalid_key", "message": submissions.INVALID_KEY})
    from backend.app.core.auth_lifetime import capture_key

    return ConnectorActor(
        key_id=key.id, key_identity=key.connector_identity, owner_id=key.user_id, capture=capture_key(key)
    )


async def _enabled(db: AsyncSession) -> bool:
    value = await db.scalar(select(Settings.value).where(Settings.key == ENABLED_KEY))
    return (value or "true").strip().lower() != "false"


async def refuse_when_disabled(db: AsyncSession) -> None:
    """The kill switch, for the camera route's API-key streams too."""
    await _require_enabled(db)


async def _require_enabled(db: AsyncSession) -> None:
    """New work only; reading and cancelling what exists stays available (spec r2 §13 kill switch)."""
    if not await _enabled(db):
        raise HTTPException(503, {"error": "connector_disabled", "message": DISABLED})


def _answer(result: protocol.SubmissionResult, status: int, *, observations: dict | None = None) -> JSONResponse:
    lang = current_language()
    body = result.model_dump(mode="json")
    for entry in body["entries"]:
        if entry.get("error"):
            entry["error"]["message"] = translate_sentence(entry["error"]["message"], lang)
    if observations is not None:
        body["observations"] = observations
    return JSONResponse(status_code=status, content=body)


async def _may(actor: ConnectorActor, permissions) -> bool:
    from backend.app.core import database

    try:
        async with database.async_session() as db:
            await submissions.fresh_key(db, actor, permissions)
    except ConnectorRefusal:
        return False
    return True


@router.get("/capabilities")
async def capabilities(
    request: Request,
    _: None = Depends(
        require_any_permission(Permission.PRINTERS_READ, Permission.QUEUE_CREATE, Permission.LIBRARY_UPLOAD)
    ),
    actor: ConnectorActor = Depends(connector_actor),
    db: AsyncSession = Depends(get_db),
):
    """What this server speaks and what THIS key may do with it -- never a grant by itself."""
    from backend.app.core.printer_scope import request_printer_scope

    server_id, epoch = await submissions.server_identity(db)
    enabled = await _enabled(db)
    unrestricted = request_printer_scope(request) is None
    may_submit = await _may(actor, submissions.SUBMIT_PERMISSIONS)
    may_upload = await _may(actor, UPLOAD_PERMISSIONS)
    may_watch = enabled and await _may(actor, (Permission.CAMERA_VIEW.value,))
    # What the slicer's Device tab may do through the plugin: each door's own right, as the door asks it.
    may_control = enabled and await _may(actor, (Permission.PRINTERS_CONTROL.value,))
    may_rfid = enabled and await _may(actor, (Permission.PRINTERS_AMS_RFID.value,))
    may_options = enabled and await _may(actor, (Permission.PRINTERS_OPTIONS.value,))
    may_read_k = enabled and await _may(actor, (Permission.KPROFILES_READ.value,))
    may_write_k = enabled and await _may(actor, (Permission.KPROFILES_UPDATE.value, Permission.KPROFILES_DELETE.value))
    return {
        "protocol_version": protocol.PROTOCOL_VERSION,
        "product": "bamdude",
        "plugin_min_version": PLUGIN_MIN_VERSION,
        "server_version": APP_VERSION,
        "connector_server_id": server_id,
        "storage_epoch": epoch,
        "actor_id": actor.key_identity,
        "enabled": enabled,
        "admitting": connector_runtime.admitting,
        "features": {
            "monitor": await _may(actor, (Permission.PRINTERS_READ.value,)),
            "library_upload": enabled and may_upload,
            "library_folders": enabled and may_upload,  # an upload names its folder; GET /folders lists them
            "submissions": enabled and may_submit,
            "auto_target": enabled and may_submit and unrestricted,
            # An AutoQueue target may leave out its model: the server takes the one the file was sliced for.
            "auto_model_from_file": True,
            "camera_snapshot": may_watch,
            "camera_stream": may_watch,
            "printer_control": may_control,
            "ams_rfid": may_rfid,
            "printer_options": may_options,
            "kprofiles_read": may_read_k,
            "kprofiles_write": may_write_k,
            "native_single_plate": True,
            "supported_options": ["bed_levelling", "flow_cali", "nozzle_offset_cali", "timelapse", "layer_inspect"],
            "supported_topologies": ["single_external", "ams"],
        },
        "limits": {
            "max_upload_bytes": await _max_upload_bytes(db),
            "max_concurrent_uploads": MAX_UPLOADS,
            "max_entries": protocol.MAX_ENTRIES,
            "max_copies_per_entry": protocol.MAX_COPIES_PER_ENTRY,
            "max_total_jobs": protocol.MAX_TOTAL_JOBS,
            "status_batch_size": STATUS_BATCH_SIZE,
            "poll_min_seconds": POLL_MIN_SECONDS,
            "submission_full_retention_days": FULL_RETENTION_DAYS,
        },
    }


@router.post("/submissions")
async def create_submission(
    request: Request,
    _body: None = Depends(bounded_json_body),
    _: None = RequirePermission(Permission.QUEUE_CREATE, Permission.LIBRARY_READ_ALL),
    actor: ConnectorActor = Depends(connector_actor),
    db: AsyncSession = Depends(get_db),
):
    """Record an immutable operation and publish its entries. 201 first answer, 200 replay, 202 still running."""
    await _require_enabled(db)
    try:
        connector_runtime.ensure_admitting()
    except ConnectorRefusal as refusal:
        raise _refused(refusal) from refusal
    try:
        body = protocol.SubmissionCreate.model_validate_json(await request.body())
    except ValidationError as exc:
        raise HTTPException(422, {"error": "invalid_request", "message": INVALID_BODY}) from exc

    async def publish():
        registered = await submissions.register(actor, body)
        # The answer is read through the proof fixed when the operation was found or recorded, never by its id.
        proof, replayed = registered.proof, not registered.created
        status = 200 if replayed else 201
        task = connector_runtime.running(proof.submission_id)
        if task is None:
            current = await submissions.result_of(proof, replayed=replayed)
            # A replay starts only what was never attempted (a coordinator that died before it began): a stale
            # "preparing" or a transient failure waits for an explicit resume, and a finished operation is read.
            if not any(entry.state == "pending" for entry in current.entries):
                await submissions.confirm(proof)
                return current, status
            task = connector_runtime.start(proof.submission_id, actor, states=submissions.NEW_ONLY)
        finished = await connector_runtime.wait(task, SUBMIT_WAIT_SECONDS)
        result = await submissions.result_of(proof, replayed=replayed)
        await submissions.confirm(proof)
        return result, status if finished else 202

    result, status = await _owned(publish, new_work=True)
    return _answer(result, status)


async def _own(
    actor: ConnectorActor, operation_id: str, server_id: str | None, storage_epoch: str | None
) -> submissions.OwnProof:
    """This key's operation, with the namespace fixed in the same read; every later read checks the row against it."""
    try:
        return await submissions.prove_own(actor, operation_id, server_id, storage_epoch)
    except ConnectorRefusal as refusal:
        raise _refused(refusal) from refusal


@router.get("/submissions/{operation_id}")
async def get_submission(
    operation_id: str,
    server_id: str | None = None,
    storage_epoch: str | None = None,
    observations: bool = False,
    cursor: str | None = Query(None, max_length=512),
    _: None = RequirePermission(Permission.QUEUE_CREATE),
    actor: ConnectorActor = Depends(connector_actor),
):
    """This key's own operation, addressed by its id. A foreign one and a missing one are the same 404.

    ``observations=1`` adds what became of each published job, followed by immutable identities only (host spec
    r2.2 §11 S3), one page at a time; ``cursor`` is the previous page's ``next_cursor``.
    """

    async def read():
        proof = await _own(actor, operation_id, server_id, storage_epoch)
        observed = await submissions.observations(actor, proof, cursor=cursor) if observations else None
        result = await submissions.result_of(proof)
        # After every read: the proof still holds, so no half of this answer came from another database.
        await submissions.confirm(proof)
        return result, observed

    result, observed = await _owned(read, new_work=False)
    return _answer(result, 200, observations=observed)


@router.post("/submissions/{operation_id}/resume")
async def resume_submission(
    operation_id: str,
    server_id: str | None = None,
    storage_epoch: str | None = None,
    _: None = RequirePermission(Permission.QUEUE_CREATE, Permission.LIBRARY_READ_ALL),
    actor: ConnectorActor = Depends(connector_actor),
    db: AsyncSession = Depends(get_db),
):
    """Run the unpublished, not permanently refused entries again. A published entry is read, never re-run."""
    await _require_enabled(db)

    async def resume():
        proof = await _own(actor, operation_id, server_id, storage_epoch)
        connector_runtime.ensure_admitting()
        await submissions.ensure_resumable(proof)
        task = connector_runtime.running(proof.submission_id)
        if task is None:
            await submissions.make_resumable(proof)
            task = connector_runtime.start(proof.submission_id, actor, states=submissions.RESUMABLE)
        finished = await connector_runtime.wait(task, SUBMIT_WAIT_SECONDS)
        result = await submissions.result_of(proof, replayed=True)
        await submissions.confirm(proof)
        return result, 200 if finished else 202

    result, status = await _owned(resume, new_work=True)
    return _answer(result, status)


@router.post("/submissions/{operation_id}/cancel")
async def cancel_submission(
    operation_id: str,
    server_id: str | None = None,
    storage_epoch: str | None = None,
    _: None = RequirePermission(Permission.QUEUE_CREATE),
    actor: ConnectorActor = Depends(connector_actor),
):
    """Fence the entries not yet published. Published jobs stay; nothing on a printer is stopped."""

    async def fence():
        proof = await _own(actor, operation_id, server_id, storage_epoch)
        await submissions.cancel(proof)
        result = await submissions.result_of(proof)
        await submissions.confirm(proof)
        return result

    return _answer(await _owned(fence, new_work=False), 200)


async def _max_upload_bytes(db: AsyncSession) -> int:
    """The administrator's cap, never above the ceiling the memory acceptance measured (spec r2 §6)."""
    value = await db.scalar(select(Settings.value).where(Settings.key == UPLOAD_BYTES_KEY))
    try:
        cap = int(value) if value else DEFAULT_MAX_UPLOAD_BYTES
    except ValueError:
        cap = DEFAULT_MAX_UPLOAD_BYTES
    return max(1, min(cap, MAX_UPLOAD_BYTES_CEILING))


def _staging_dir() -> Path:
    from backend.app.core.config import settings

    path = Path(settings.base_dir) / "connector-uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


async def _receive(request: Request, target: Path, cap: int) -> None:
    """Every chunk counted, whatever Content-Length said; written to our own file, never accumulated in memory."""
    import asyncio

    size = 0
    handle = await asyncio.to_thread(open, target, "wb")
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > cap:
                raise HTTPException(413, {"error": "upload_too_large", "message": UPLOAD_TOO_LARGE})
            await asyncio.to_thread(handle.write, chunk)
    finally:
        await asyncio.to_thread(handle.close)


async def _folder_actor(request: Request, db: AsyncSession):
    """The key's owner as a folder actor, with the "sees all" every library name check uses -- never decided here."""
    from backend.app.services.library_folder_access import request_actor

    return await request_actor(request, db, None)


async def _upload_folder(request: Request, db: AsyncSession, folder_id: int | None):
    """Where the upload goes: ``(folder, None)``, or ``(None, reason)`` -- the root. A folder the key's owner may not
    write, a read-only share or a folder deleted since the person chose it puts the file in the root and says so; it
    is never a refusal (owner, 2026-12-05)."""
    from sqlalchemy.orm import selectinload

    from backend.app.models.library import LibraryFolder
    from backend.app.services.library_folder_access import get_writable_folder

    if folder_id is None:
        return None, None
    try:
        await get_writable_folder(db, folder_id, await _folder_actor(request, db))
    except HTTPException:
        return None, FOLDER_UNAVAILABLE
    # Products loaded with it, as the library's own upload does: the file inherits the folder's products.
    query = select(LibraryFolder).where(LibraryFolder.id == folder_id).options(selectinload(LibraryFolder.products))
    folder = (await db.execute(query)).scalar_one_or_none()
    if folder is None or (folder.is_external and folder.external_readonly):
        return None, FOLDER_UNAVAILABLE
    return folder, None


async def _folder_path(db: AsyncSession, folder_id: int | None) -> str | None:
    """The folder's names from the top, joined with `` / ``; a ``parent_id`` loop cannot hang."""
    from backend.app.models.library import LibraryFolder

    names, seen = [], set()
    while folder_id is not None and folder_id not in seen:
        seen.add(folder_id)
        query = select(LibraryFolder.name, LibraryFolder.parent_id).where(LibraryFolder.id == folder_id)
        row = (await db.execute(query)).first()
        if row is None:
            break
        names.append(row.name)
        folder_id = row.parent_id
    return " / ".join(reversed(names)) or None


async def _ingest(request: Request, actor: ConnectorActor, filename: str, cap: int, folder_id: int | None = None):
    """The owned upload work: receive, then the library's own ingest, then visibility -- in a fresh session."""
    import asyncio

    from backend.app.api.routes.library import store_library_upload
    from backend.app.core import database
    from backend.app.models.library import LibraryFile
    from backend.app.schemas.library import FileUploadResponse
    from backend.app.services.library_preview_jobs import Authority

    staging = _staging_dir() / f"{uuid.uuid4().hex}.part"
    try:
        try:
            await _receive(request, staging, cap)
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise HTTPException(507, {"error": "storage_full", "message": STORAGE_FULL}) from exc
            raise HTTPException(500, {"error": "upload_failed", "message": UPLOAD_FAILED}) from exc
        async with database.async_session() as db:
            try:
                key = await submissions.fresh_key(db, actor, UPLOAD_PERMISSIONS)
                folder, fallback = await _upload_folder(request, db, folder_id)

                async def store(target):
                    return await store_library_upload(
                        db,
                        filename=filename,
                        # The received file itself: the ingest moves it into the library, never reads it whole.
                        staged=staging,
                        target_folder=target,
                        created_by_id=key.user_id,
                        authority=Authority.api_key(key.id, capture=actor.capture),
                    )

                try:
                    result = await store(folder)
                except HTTPException as exc:
                    # A share that refuses the file (unplugged, not writable, a name taken there) refuses before
                    # anything is written: the same file goes to the root. A file the library refuses as a file is
                    # refused again there, and answered as today.
                    if folder is None or exc.status_code not in (400, 403, 409):
                        raise
                    result, fallback = await store(None), FOLDER_REFUSED
            except HTTPException as exc:
                text = exc.detail if isinstance(exc.detail, str) else UPLOAD_FAILED
                if exc.status_code in (400, 415, 422):
                    raise HTTPException(422, {"error": "invalid_file", "message": text}) from exc
                raise HTTPException(exc.status_code, {"error": "upload_failed", "message": text}) from exc
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise HTTPException(507, {"error": "storage_full", "message": STORAGE_FULL}) from exc
                raise
            file_id, outcome, superseded = result.file.id, result.outcome, result.superseded_name
        # Visibility before anything about the row is answered (B2/B7): fresh rights, the row as it is now.
        async with database.async_session() as db:
            try:
                await submissions.fresh_key(db, actor, UPLOAD_PERMISSIONS)
            except ConnectorRefusal as refusal:
                raise _refused(refusal) from refusal
            row = (await db.execute(LibraryFile.active().where(LibraryFile.id == file_id))).scalar_one_or_none()
            if row is None:
                raise HTTPException(409, {"error": "exists_not_visible", "message": NOT_VISIBLE})
            # Where the file IS: a deduplicated file stays where it was, whatever folder was asked for.
            placed = {
                "folder_id": row.folder_id,
                "folder_path": await _folder_path(db, row.folder_id),
                "folder_fallback": fallback,
            }
            return (
                FileUploadResponse(
                    id=row.id,
                    filename=row.filename,
                    file_type=row.file_type,
                    file_tags=row.file_tags or [],
                    file_size=row.file_size,
                    thumbnail_path=row.thumbnail_path,
                    duplicate_of=row.id if outcome != "created" else None,
                    outcome=outcome,
                    superseded_name=superseded,
                    metadata=row.file_metadata,
                ).model_dump(mode="json")
                | {"file_hash": row.file_hash}
                | placed
            )
    finally:
        await asyncio.to_thread(staging.unlink, True)


@router.post("/files")
async def upload_file(
    request: Request,
    filename: str,
    folder_id: int | None = None,
    _: None = RequirePermission(Permission.LIBRARY_UPLOAD, Permission.LIBRARY_READ_ALL),
    actor: ConnectorActor = Depends(connector_actor),
    db: AsyncSession = Depends(get_db),
):
    """A sliced 3MF into the library as raw bytes. The upload queues nothing; a refused print keeps the file.

    ``folder_id`` names the library folder it goes into; one the key's owner cannot put it in is the root, and the
    answer says where the file is (``folder_id``, ``folder_path``) and why it is not where asked (``folder_fallback``).
    """
    from backend.app.utils.filename import InvalidFilenameError, validate_print_filename

    await _require_enabled(db)
    try:
        validate_print_filename(filename)
    except InvalidFilenameError as exc:
        raise HTTPException(422, {"error": "invalid_file", "message": str(exc)}) from exc
    if not filename.lower().endswith(".3mf"):
        raise HTTPException(422, {"error": "invalid_file", "message": NOT_A_3MF})
    cap = await _max_upload_bytes(db)
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > cap:
        raise HTTPException(413, {"error": "upload_too_large", "message": UPLOAD_TOO_LARGE})
    await db.commit()  # nothing of this request's session is held across the transfer
    try:
        return await connector_runtime.run_upload(lambda: _ingest(request, actor, filename, cap, folder_id))
    except ConnectorRefusal as refusal:
        raise _refused(refusal) from refusal


@router.get("/folders")
async def list_folders(
    request: Request,
    _: None = RequirePermission(Permission.LIBRARY_UPLOAD, Permission.LIBRARY_READ_ALL),
    actor: ConnectorActor = Depends(connector_actor),
    db: AsyncSession = Depends(get_db),
):
    """The library folders an upload of this key may go into, by the folder rule of its owner: every folder the
    owner may put a file in, but a read-only share. Each carries its path from the top, sorted by it."""
    from backend.app.services.library_folder_access import can_write_folder, load_folder_index

    await _require_enabled(db)
    folder_actor = await _folder_actor(request, db)
    index = await load_folder_index(db, with_files=False)

    def path(folder) -> str:
        names, seen = [], set()
        while folder is not None and folder.id not in seen:
            seen.add(folder.id)
            names.append(folder.name)
            folder = index.folders.get(folder.parent_id) if folder.parent_id is not None else None
        return " / ".join(reversed(names))

    rows = [
        {"id": folder.id, "parent_id": folder.parent_id, "name": folder.name, "path": path(folder)}
        for folder in index.folders.values()
        if can_write_folder(folder, folder_actor) and not (folder.is_external and folder.external_readonly)
    ]
    rows.sort(key=lambda row: (row["path"].casefold(), row["id"]))
    return {"folders": rows}
