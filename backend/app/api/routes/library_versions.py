"""The new-version API of a library file (spec library-file-new-version r3, §1–§2).

Before the bytes go, ``name-check`` tells the upload dialog which rows of the target folder carry the same name
(Unicode case folding) and are the caller's to change — a hidden or foreign row is never named. A version is staged
first (the comparison: plate pairing and part changes), then committed through the one version door with the
operator's pairing. A stage belongs to its caller and its file, lives thirty minutes and does not outlive a restore.
"""

from __future__ import annotations

import asyncio
import errno
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._workshop_rights import GATES, ensure_consequence
from backend.app.api.routes.library_thumbnail_jobs import request_authority
from backend.app.core.auth import (
    RequestCredentials,
    request_credentials,
    require_ownership_permission,
    require_permission,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.user import User
from backend.app.schemas.library_version import (
    NameCheckRequest,
    NameCheckResponse,
    NameMatch,
    PreviousVersion,
    VersionCommit,
    VersionComparison,
    VersionState,
    VersionWritten,
)
from backend.app.services import drukarmy_files, library_versions as versions
from backend.app.services.library_identity import LibraryIdentity

router = APIRouter(prefix="/library", tags=["library"])

_READ = require_ownership_permission(Permission.LIBRARY_READ_ALL, Permission.LIBRARY_READ_OWN)
_UPDATE = require_ownership_permission(Permission.LIBRARY_UPDATE_ALL, Permission.LIBRARY_UPDATE_OWN)


def _may_change(row: LibraryFile, user: User | None, can_update_all: bool) -> bool:
    return can_update_all or (user is not None and row.created_by_id == user.id)


def _actor_id(read: tuple[User | None, bool]) -> int | None:
    return read[0].id if read[0] is not None else None


async def _changeable_file(db: AsyncSession, file_id: int, read, update) -> LibraryFile:
    """The file, if the caller sees it (else 404) and may change it (else 403)."""
    from backend.app.api.routes.library import _ensure_library_file_visible

    user, can_read_all = read
    row = _ensure_library_file_visible(await db.get(LibraryFile, file_id, populate_existing=True), user, can_read_all)
    if not _may_change(row, user, update[1]):
        raise HTTPException(status_code=403, detail="You can only update your own files")
    return row


async def _access(db: AsyncSession, request: Request, current_user: User | None):
    from backend.app.services.library_ingest import read_access

    return await read_access(db, authority=await request_authority(request, current_user))


@router.post("/name-check", response_model=NameCheckResponse)
async def name_check(
    body: NameCheckRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    read: tuple[User | None, bool] = Depends(_READ),
    update: tuple[User | None, bool] = Depends(_UPDATE),
) -> NameCheckResponse:
    """The rows of ``folder_id`` (``None`` = the root) whose names equal the asked ones — Unicode case folding,
    decided by the database through ``core/case_folding`` on both sides, never here — that the caller sees and may
    change, and that can take a version (a sliced file outside a read-only share): the "is this a new version of
    X?" candidates. A row that could not take a version is never offered — the answer would only be a refusal."""
    from backend.app.api.routes.library import _library_file_visible
    from backend.app.models.library import LibraryFolder

    user, can_read_all = read
    names = list(dict.fromkeys(body.names))
    matches: dict[str, list[NameMatch]] = {}
    if not names:
        return NameCheckResponse(matches=matches)
    folded_names = (await db.execute(select(*[func.lower(literal(name)) for name in names]))).one()
    asked_by_fold: dict[str, list[str]] = {}
    for name, folded in zip(names, folded_names, strict=True):
        asked_by_fold.setdefault(folded, []).append(name)
    query = (
        select(LibraryFile, func.lower(LibraryFile.filename), LibraryFolder.external_readonly)
        .outerjoin(LibraryFolder, LibraryFolder.id == LibraryFile.folder_id)
        .where(LibraryFile.deleted_at.is_(None), func.lower(LibraryFile.filename).in_(sorted(asked_by_fold)))
        .where(LibraryFile.folder_id.is_(None) if body.folder_id is None else LibraryFile.folder_id == body.folder_id)
        .order_by(LibraryFile.id)
    )
    for row, folded, readonly in (await db.execute(query)).all():
        if (row.file_type or "").lower() not in versions.PRINTABLE_TYPES or (row.is_external and readonly):
            continue
        if not _library_file_visible(row, user, can_read_all) or not _may_change(row, user, update[1]):
            continue
        for asked in asked_by_fold.get(folded, []):
            matches.setdefault(asked, []).append(
                NameMatch(id=row.id, filename=row.filename, identity=versions.identity_token(row))
            )
    return NameCheckResponse(matches=matches)


async def _stage(db, request, row, staged: Path, read, current_user, *, origin: str) -> VersionComparison:
    try:
        _stage_row, comparison = await versions.stage_version(
            db,
            row=row,
            staged=staged,
            actor_id=_actor_id(read),
            origin=origin,
            access=await _access(db, request, current_user),
            theirs=await drukarmy_files.is_theirs(db, row.id),
        )
    except versions.VersionRefused as refused:
        raise versions.refusal_http(refused) from refused
    return VersionComparison(**comparison)


@router.post("/files/{file_id}/versions/stage", response_model=VersionComparison)
async def stage_new_version(
    file_id: int,
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    read: tuple[User | None, bool] = Depends(_READ),
    update: tuple[User | None, bool] = Depends(_UPDATE),
) -> VersionComparison:
    """Upload the new bytes of a file and compare them with its current version; nothing changes yet."""
    from backend.app.api.routes.library import spool_upload
    from backend.app.services.model_import import new_staging_file, storage_full

    row = await _changeable_file(db, file_id, read, update)
    staged = await asyncio.to_thread(new_staging_file)
    try:
        try:
            await asyncio.to_thread(spool_upload, file.file, staged)
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise storage_full() from exc
            raise
        return await _stage(db, request, row, staged, read, current_user, origin="upload")
    except BaseException:
        # A registered stage owns its file; anything that failed before registering leaves nothing behind.
        if not versions.stage_owns(staged):
            await asyncio.shield(asyncio.to_thread(staged.unlink, True))
        raise


@router.post("/files/{file_id}/versions/stage-previous", response_model=VersionComparison)
async def stage_previous_version(
    file_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    read: tuple[User | None, bool] = Depends(_READ),
    update: tuple[User | None, bool] = Depends(_UPDATE),
) -> VersionComparison:
    """«Повернути попередню версію»: the previous version's bytes, staged like an upload — only where they are kept."""
    from backend.app.api.routes.library import to_absolute_path
    from backend.app.services.model_import import new_staging_file

    row = await _changeable_file(db, file_id, read, update)
    previous = await db.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    source = to_absolute_path(previous.relative_path) if previous is not None and previous.relative_path else None
    if source is None or not await asyncio.to_thread(source.is_file):
        raise versions.refusal_http(versions.VersionRefused("version_no_previous_bytes"))
    expected = previous.file_hash
    staged = await asyncio.to_thread(new_staging_file)
    try:
        await asyncio.to_thread(shutil.copyfile, source, staged)
        if await asyncio.to_thread(versions.sha256_file, staged) != expected:
            raise versions.refusal_http(versions.VersionRefused("version_no_previous_bytes"))
        return await _stage(db, request, row, staged, read, current_user, origin="revert")
    except BaseException:
        if not versions.stage_owns(staged):
            await asyncio.shield(asyncio.to_thread(staged.unlink, True))
        raise


async def _ensure_rename_rights(db: AsyncSession, creds: RequestCredentials, library_file_id: int, renames) -> None:
    """Keeping a renamed part writes the product (its alias): ``products:update``; a part the orders acquired
    reaches the orders too — ``orders:update``, as merging parts does (O24)."""
    try:
        await creds.check(GATES[Permission.PRODUCTS_UPDATE])
    except HTTPException as refused:
        if refused.status_code != 403:
            raise
        raise versions.refusal_http(versions.VersionRefused("version_rename_forbidden")) from refused
    if await versions.renamed_parts_procured(db, library_file_id, [old for old, _new in renames]):
        await ensure_consequence(creds, Permission.ORDERS_UPDATE)


@router.post("/files/{file_id}/versions", response_model=VersionWritten)
async def commit_version(
    file_id: int,
    body: VersionCommit,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    read: tuple[User | None, bool] = Depends(_READ),
    update: tuple[User | None, bool] = Depends(_UPDATE),
    creds: RequestCredentials = Depends(request_credentials),
) -> VersionWritten:
    """Write the staged bytes as the file's new version, with the operator's plate pairs and agreed renames."""
    row = await _changeable_file(db, file_id, read, update)
    try:
        stage = versions.take_stage(body.stage_id, _actor_id(read), file_id)
    except versions.VersionRefused as refused:
        raise versions.refusal_http(refused) from refused
    try:
        if body.identity != stage.identity or versions.identity_token(row) != stage.identity:
            raise versions.VersionRefused("source_changed")
        decision = versions.decision_for(row.file_metadata, stage.metadata, body.plate_pairs, body.accepted_renames)
        if decision.accepted_renames:
            await _ensure_rename_rights(db, creds, row.id, decision.accepted_renames)
        access = await _access(db, request, current_user)
    except versions.VersionRefused as refused:
        versions.drop_stage(stage)
        raise versions.refusal_http(refused) from refused
    except HTTPException:
        raise  # a missing right: nothing was written, the stage stays, the operator may retry without the rename
    # Past this point the write may have moved the staged file, so the stage ends with the call whatever it says:
    # a retry after a failure is «stage expired» (upload again), never a 500 on a file that is gone.
    try:
        outcome = await versions.write_version(
            db,
            identity=LibraryIdentity.capture(row),
            staged=stage.path,
            access=access,
            actor=current_user,
            origin=stage.origin,
            decision=decision,
            theirs=await drukarmy_files.is_theirs(db, file_id),
            authority=await request_authority(request, current_user),
        )
    except versions.VersionRefused as refused:
        raise versions.refusal_http(refused) from refused
    finally:
        versions.drop_stage(stage)
    written = outcome.file
    return VersionWritten(
        id=written.id,
        filename=written.filename,
        file_hash=written.file_hash,
        file_size=written.file_size,
        outcome=outcome.kind,
    )


@router.get("/files/{file_id}/version", response_model=VersionState)
async def get_file_version(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_READ),
) -> VersionState:
    """The file's kept previous version, if any."""
    from backend.app.api.routes.library import _ensure_library_file_visible, to_absolute_path

    row = _ensure_library_file_visible(await db.get(LibraryFile, file_id), *read)
    previous = await db.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    if previous is None:
        return VersionState()
    source = to_absolute_path(previous.relative_path) if previous.relative_path else None
    has_bytes = source is not None and await asyncio.to_thread(source.is_file)
    return VersionState(
        previous=PreviousVersion(
            file_hash=previous.file_hash,
            origin=previous.origin,
            created_at=previous.created_at,
            has_bytes=has_bytes,
        )
    )
