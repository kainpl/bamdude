"""Moving a library file's waiting work to a new version (spec library-file-new-version r3, §3–§4).

``preview`` reads what the move would do — every waiting queue job of the file and every order line it serves, with
the decisions the operator still owes; ``apply`` does it for the revision the operator saw, all or nothing
(``services/version_migration``). The jobs are the caller's by the queue's own update right and printer scope —
a job out of reach stays where it is and says so. Each further consequence asks its own right before anything is
written: the order lines (``orders:update``), the new AutoQueue prints (``queue:create``), the removed or cancelled
jobs (``queue:delete_*``) and, for a replacement file, the products whose links move (``products:update``).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._workshop_rights import GATES, ensure_consequence
from backend.app.core.auth import (
    RequestCredentials,
    request_credentials,
    require_ownership_permission,
    require_permission,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import allows, request_printer_scope
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.user import User
from backend.app.schemas.version_migration import (
    MigrationApplyRequest,
    MigrationPreviewOut,
    MigrationPreviewRequest,
    MigrationResultOut,
)
from backend.app.services import version_migration as migration

router = APIRouter(prefix="/library", tags=["library"])

_READ = require_ownership_permission(Permission.LIBRARY_READ_ALL, Permission.LIBRARY_READ_OWN)
_QUEUE_UPDATE = require_ownership_permission(Permission.QUEUE_UPDATE_ALL, Permission.QUEUE_UPDATE_OWN)
_QUEUE_CREATE = require_permission(Permission.QUEUE_CREATE)
_QUEUE_DELETE = require_ownership_permission(Permission.QUEUE_DELETE_ALL, Permission.QUEUE_DELETE_OWN)

_MODELS = {"print_queue": PrintQueueItem, "auto_queue": AutoQueueItem}


def refusal(code: str, status_code: int = 409) -> HTTPException:
    return HTTPException(status_code, {"error": code, "message": migration.VERSION_MIGRATION_MESSAGES[code]})


async def _visible(db: AsyncSession, file_id: int | None, read: tuple[User | None, bool]) -> None:
    """A file the caller does not see is a 404, as everywhere in the library."""
    from backend.app.api.routes.library import _ensure_library_file_visible

    if file_id is not None:
        _ensure_library_file_visible(await db.get(LibraryFile, file_id), read[0], read[1])


async def _preview(db: AsyncSession, request: Request, file_id: int, replacement_id, decide, update):
    user, can_update_all = update
    try:
        return await migration.preview(
            db,
            library_file_id=file_id,
            replacement_file_id=replacement_id,
            actor_id=user.id if user is not None else None,
            can_update_all=can_update_all,
            scope=request_printer_scope(request),
            decide=decide,
        )
    except LookupError as missing:
        raise HTTPException(404, "Library file not found") from missing
    except migration.VersionMigrationTooLarge as too_large:
        raise refusal("version_migration_too_large") from too_large


@router.post("/files/{file_id}/version-migration/preview", response_model=MigrationPreviewOut)
async def preview_migration(
    file_id: int,
    body: MigrationPreviewRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_READ),
    update: tuple[User | None, bool] = Depends(_QUEUE_UPDATE),
    creds: RequestCredentials = Depends(request_credentials),
) -> MigrationPreviewOut:
    """What moving the file's waiting work to its current bytes (or to ``replacement_file_id``) would do."""
    await _visible(db, file_id, read)
    await _visible(db, body.replacement_file_id, read)
    pre = await _preview(db, request, file_id, body.replacement_file_id, body.decide, update)
    out = MigrationPreviewOut.model_validate(pre)
    # A reader narrows by the caller's printer scope: a job on a printer outside it is never moved (it is
    # ``not_in_scope``) and is only counted here, not named.
    scope = request_printer_scope(request)
    shown = [job for job in out.jobs if job.table != "print_queue" or allows(scope, job.printer_id)]
    # An order line's need and what moving would add or remove are order figures: only for a reader of orders (the
    # jobs' own line ids are what the queue already shows).
    lines = out.lines if await creds.allows(GATES[Permission.ORDERS_READ]) else []
    return out.model_copy(update={"jobs": shown, "hidden_jobs": len(out.jobs) - len(shown), "lines": lines})


async def _ensure_consequences(
    db: AsyncSession, creds: RequestCredentials, pre: migration.MigrationPreview, decide: dict[str, str]
) -> None:
    """Every right the apply's consequences reach, asked before anything is written."""
    reach = migration.consequences(pre, decide)
    if reach.touches_lines:
        await ensure_consequence(creds, Permission.ORDERS_UPDATE)
    if reach.adds:
        await creds.check(_QUEUE_CREATE)
    if reach.removed:
        user, can_delete_all = await creds.check(_QUEUE_DELETE)
        if not can_delete_all:
            for table, row_id in reach.removed:
                row = await db.get(_MODELS[table], row_id)
                if row is None or user is None or row.created_by_id != user.id:
                    raise HTTPException(403, "You can only delete your own queue items")
    if pre.replacement_id is not None and await migration.linked_products(db, pre.file_id):
        await ensure_consequence(creds, Permission.PRODUCTS_UPDATE)


@router.post("/files/{file_id}/version-migration/apply", response_model=MigrationResultOut)
async def apply_migration(
    file_id: int,
    body: MigrationApplyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_READ),
    update: tuple[User | None, bool] = Depends(_QUEUE_UPDATE),
    creds: RequestCredentials = Depends(request_credentials),
) -> MigrationResultOut:
    """Move the work as the preview with ``revision`` said — all of it, or nothing and 409."""
    await _visible(db, file_id, read)
    await _visible(db, body.replacement_file_id, read)
    decide = dict(body.decide)
    pre = await _preview(db, request, file_id, body.replacement_file_id, decide, update)
    if pre.revision != body.revision:
        raise refusal("version_preview_changed")
    await _ensure_consequences(db, creds, pre, decide)
    # The apply opens its own sessions: this request's read transaction ends first.
    await db.rollback()
    user, can_update_all = update
    try:
        result = await migration.apply(
            library_file_id=file_id,
            replacement_file_id=body.replacement_file_id,
            decisions=migration.MigrationDecisions(revision=body.revision, decide=decide),
            actor_id=user.id if user is not None else None,
            can_update_all=can_update_all,
            scope=request_printer_scope(request),
        )
    except LookupError as missing:
        raise HTTPException(404, "Library file not found") from missing
    except migration.VersionPreviewChanged as changed:
        raise refusal("version_preview_changed") from changed
    except migration.VersionMigrationTooLarge as too_large:
        raise refusal("version_migration_too_large") from too_large
    except migration.VersionFolderLinked as linked:
        raise refusal("version_folder_linked") from linked
    return MigrationResultOut.model_validate(result)
