"""«Remove from the library once it has started printing» (N07, upstream #3880): who may ask it, and what it removes.

One rule, the library's own Delete: ``library:delete_all`` for any file, ``library:delete_own`` for the asker's own
file; a file with no owner needs ``delete_all``. The doors that take the request -- the printer queue's add and its
Run next, the AutoQueue's add and a direct print of a library file -- ask :func:`ensure_may_remove` with the
request's credentials. A queued job stores the file's incarnation (:func:`removal_identity`), never a flag or a
path, and its removal is a delayed write: when the print has started the dispatch asks
:func:`author_may_remove` of the job's author again, and removes nothing when the file changed meanwhile. A file
on an external share is never removed, so it asks nothing.
"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend.app.core.auth import RequestCredentials, require_permission
from backend.app.core.permissions import Permission
from backend.app.services.library_identity import LibraryIdentity

_DELETE_ALL = require_permission(Permission.LIBRARY_DELETE_ALL)
_DELETE_OWN = require_permission(Permission.LIBRARY_DELETE_OWN)


def removal_identity(library_file) -> dict | None:
    """What a queued job stores to remove ``library_file`` later: its incarnation, or nothing for an external one."""
    if library_file is None or library_file.is_external:
        return None
    return asdict(LibraryIdentity.capture(library_file))


def stored_removal(value) -> LibraryIdentity | None:
    """A queue row's ``cleanup_library_identity`` read back; anything else is no removal."""
    if not isinstance(value, dict):
        return None
    try:
        return LibraryIdentity(**value)
    except TypeError:
        return None


async def ensure_may_remove(creds: RequestCredentials, user, library_file) -> None:
    """Refuse a request to remove ``library_file`` once it prints that its caller may not delete (403).

    A file the caller may not read is the 404 the queue's own door gives, never this refusal: the answer must
    not tell an unreadable file from a missing one. A missing file asks nothing -- the writer refuses it.
    """
    if library_file is None or library_file.is_external:
        return
    from backend.app.services.queue_add import ensure_source_visible

    ensure_source_visible(user, library_file=library_file)
    if await creds.allows(_DELETE_ALL):
        return
    owner = library_file.created_by_id
    if user is not None and owner is not None and owner == user.id and await creds.allows(_DELETE_OWN):
        return
    raise HTTPException(
        403,
        "Removing the file from the library once it prints needs library:delete_all, "
        "or library:delete_own on your own file",
    )


async def author_may_remove(db, attribution, library_file) -> bool:
    """Whether the queued job's author still may delete ``library_file`` (the delayed write's recheck).

    ``attribution`` is the job's captured author (``auth_lifetime.AccountCapture``): no author, a replaced or
    disabled account, or a right taken away since the job was queued removes nothing.
    """
    from backend.app.models.user import User

    if attribution is None or library_file is None:
        return False
    author = await db.scalar(
        select(User)
        .options(selectinload(User.groups))
        .where(User.id == attribution.user_id, User.account_identity == attribution.account_identity)
    )
    if author is None or not author.is_active:
        return False
    if author.has_permission(Permission.LIBRARY_DELETE_ALL.value):
        return True
    return author.has_permission(Permission.LIBRARY_DELETE_OWN.value) and library_file.created_by_id == author.id
