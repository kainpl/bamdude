"""«Remove from the library once it has started printing» (N07, upstream #3880): who may ask it, and what it removes.

One rule, the library's own Delete: ``library:delete_all`` for any file, ``library:delete_own`` for the asker's own
file; a file with no owner needs ``delete_all``. The doors that take the request -- the printer queue's add and its
Run next, the AutoQueue's add and a direct print of a library file -- ask :func:`ensure_may_remove` with the
request's credentials. A queued job stores the file's incarnation (:func:`removal_identity`), never a flag or a
path, and its removal is a delayed write: when the print has started the dispatch asks the job's author again
inside the deleting transaction (:func:`recheck_author` under the account guard, before the plan's rows;
:func:`ensure_still_removable` on the locked row), and removes nothing when the file changed meanwhile. A file
on an external share is never removed, so it asks nothing. A file a Workshop product prints from is never
removed either: the removal is for good (no trash), and the product's plates would go with it.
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

#: :func:`recheck_author`'s answer for an author who may delete any file.
ANY_FILE = 0


class RemovalSkipped(Exception):
    """The delayed removal's recheck said no: the file stays, and so does the job's link to it."""


async def names_a_product(db, file_id: int) -> bool:
    """Whether a Workshop product prints from the file: a plate of it or a link to it (the file's ``products``).

    A product only made from it (``origin_file_id``) with neither does not print from it: removing the file clears
    that origin and nothing else (``purge_file_product_links``), as a File Manager delete does.
    """
    from backend.app.models.product import ProductPlate, product_files

    for statement in (
        select(ProductPlate.id).where(ProductPlate.library_file_id == file_id),
        select(product_files.c.product_id).where(product_files.c.library_file_id == file_id),
    ):
        if await db.scalar(statement.limit(1)) is not None:
            return True
    return False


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


async def ensure_may_remove(db, creds: RequestCredentials, user, library_file) -> None:
    """Refuse a request to remove ``library_file`` once it prints that its caller may not delete (403), or that a
    Workshop product prints from (409).

    A file the caller may not read is the 404 the queue's own door gives, never this refusal: the answer must
    not tell an unreadable file from a missing one. A missing file asks nothing -- the writer refuses it. An API
    key has no person of its own, so only ``library:delete_all`` (its scope and its owner's) lets it ask.
    """
    if library_file is None or library_file.is_external:
        return
    from backend.app.services.queue_add import ensure_source_visible

    ensure_source_visible(user, library_file=library_file)
    owner = library_file.created_by_id
    own = user is not None and owner is not None and owner == user.id
    if not (await creds.allows(_DELETE_ALL) or (own and await creds.allows(_DELETE_OWN))):
        raise HTTPException(
            403,
            "Removing the file from the library once it prints needs library:delete_all, "
            "or library:delete_own on your own file",
        )
    if await names_a_product(db, library_file.id):
        raise HTTPException(
            409,
            "A Workshop product prints from this file, so it cannot be removed from the library once it prints",
        )


async def recheck_author(db, attribution) -> int:
    """The delayed write's recheck of the job's author, first in the deleting transaction (``first=``).

    ``attribution`` is who the job is for: a queued job's captured author (``auth_lifetime.AccountCapture``), or a
    direct print's request authority. The account's lifetime guard is taken before anything else, so a deactivation
    or a change of the account's groups or role cannot commit between this answer and the removal (a group's own
    permissions are edited, and a group is deleted, without it, as for the File Manager's delete). Answers
    :data:`ANY_FILE` for ``library:delete_all``, else the author's id (``delete_own``: their own file only, asked of
    the locked row by :func:`ensure_still_removable`); no author, a replaced or disabled account, or no delete right
    at all raises :class:`RemovalSkipped`.
    """
    from backend.app.core.auth_lifetime import guard_accounts
    from backend.app.models.user import User

    if attribution is None:
        raise RemovalSkipped("the job has no author")
    try:
        await guard_accounts(db, [attribution])
    except HTTPException as refused:
        raise RemovalSkipped("the job's author is gone or disabled") from refused
    author = await db.scalar(
        select(User)
        .options(selectinload(User.groups))
        .where(User.account_identity == attribution.account_identity)
        .execution_options(populate_existing=True)
    )
    if author.has_permission(Permission.LIBRARY_DELETE_ALL.value):
        return ANY_FILE
    if author.has_permission(Permission.LIBRARY_DELETE_OWN.value):
        return author.id
    raise RemovalSkipped("the job's author may not delete library files")


async def ensure_still_removable(db, library_file, author: int) -> None:
    """The recheck on the row the deleting plan holds: the author's own file under ``delete_own`` (``author`` from
    :func:`recheck_author`), not in the trash (someone chose to delete it there, restorably), and no Workshop
    product."""
    if author != ANY_FILE and library_file.created_by_id != author:
        raise RemovalSkipped("the file is not its author's own")
    if library_file.deleted_at is not None:
        raise RemovalSkipped("the file is in the trash")
    if await names_a_product(db, library_file.id):
        raise RemovalSkipped("a Workshop product prints from it")
