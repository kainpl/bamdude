"""Personal access codes for the virtual printers (N37, upstream d1d0e2f98 / 416c410dd, #1430, #3602).

A slicer signs in to a printer with one shared access code, so a virtual printer could never tell
who sent a file: its jobs had no author ("no person" for the printer and filament scopes). Each
person can have a code of their own (``User.slicer_access_code``, m299): typed into their slicer
instead of the virtual printer's code, it is the same sign-in for the slicer, and the upload is
theirs -- the File Manager file and the queue jobs carry them as their creator, and the printer
scope (N62) and the filament scope (N52) judge the job by them.

⚠️ **One rule** -- :func:`refusal` -- answers both the sign-in and the Connect slicer page, so the
page never lists a virtual printer the sign-in would refuse, and the other way round. It is read
fresh at every sign-in, again on the publication session before an upload is written
(:func:`current_sender`), and before every command the bridge would pass to the printer
(:func:`may_control_printer`). So deactivating someone, taking a permission away, moving a
printer out of their reach or replacing their code stops their next sign-in, upload and command at
once; a slicer session already open, which only receives the printer's live status, is asked again
every 30 s (:func:`holds`) and closed. Never in proxy mode: the real printer checks that sign-in
itself.

A code is never logged and never answered to anyone but its owner.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.auth_lifetime import AccountCapture, capture_account, guard_accounts
from backend.app.core.permissions import Permission
from backend.app.models.user import User

if TYPE_CHECKING:
    from backend.app.services.library_ingest import LibraryReadAccess

logger = logging.getLogger(__name__)

CODE_LENGTH = 8

# What a person must be allowed to do to send to a virtual printer in a mode: every mode stores
# the file in the File Manager, the two queue modes also queue it. Proxy mode is not here: the
# real printer checks that sign-in.
MODE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "file_manager": (Permission.LIBRARY_UPLOAD.value,),
    "print_queue": (Permission.LIBRARY_UPLOAD.value, Permission.QUEUE_CREATE.value),
    "auto_queue": (Permission.LIBRARY_UPLOAD.value, Permission.QUEUE_CREATE.value),
}


class SenderRefused(Exception):
    """The person a personal-code upload stands for may no longer send to this virtual printer."""


@dataclass(frozen=True)
class Sender:
    """Who a personal-code sign-in stands for: the account, captured at the sign-in, and its code.

    The code is kept only to be compared again (:func:`current_sender`): a person who replaces it
    stops what the old one signed in. ``repr`` leaves it out, so a log of the object cannot carry it.
    """

    account: AccountCapture
    code: str

    @property
    def user_id(self) -> int:
        return self.account.user_id

    def __repr__(self) -> str:
        return f"Sender(user_id={self.user_id})"


def needed_permissions(mode: str | None, target_printer_id: int | None) -> tuple[str, ...] | None:
    """What sending to a virtual printer in ``mode`` takes; None where a personal code never works."""
    needed = MODE_PERMISSIONS.get(mode or "")
    if needed is not None and target_printer_id is not None:
        # The slicer then shows that printer's live state through the virtual printer.
        needed = (*needed, Permission.PRINTERS_READ.value)
    return needed


async def _code_in_use(db: AsyncSession, code: str) -> bool:
    from backend.app.models.printer import Printer
    from backend.app.models.virtual_printer import VirtualPrinter

    for column in (User.slicer_access_code, VirtualPrinter.access_code, Printer.access_code):
        if (await db.execute(select(column).where(column == code).limit(1))).first() is not None:
            return True
    return False


async def new_code(db: AsyncSession) -> str:
    """A fresh code: 8 digits like a printer's, used by no person, virtual printer or printer.

    A virtual printer checks its own code first (and one with a target, the printer's), so a
    personal code equal to one of them would never name its person.
    """
    for _ in range(50):
        code = "".join(secrets.choice("0123456789") for _ in range(CODE_LENGTH))
        if not await _code_in_use(db, code):
            return code
    raise RuntimeError("could not find a free access code")


async def code_for(db: AsyncSession, user: User, *, renew: bool = False) -> str:
    """The person's code, made on first use or when ``renew`` (the old one stops working). Commits."""
    if user.slicer_access_code and not renew:
        return user.slicer_access_code
    code = await new_code(db)
    user.slicer_access_code = code
    await db.commit()
    logger.info("New virtual printer access code for user %s", user.id)
    return code


async def refusal(db: AsyncSession, user: User, *, mode: str | None, target_printer_id: int | None) -> str | None:
    """Why ``user`` may not sign in to a virtual printer with their code now, or None if they may.

    The one rule for the sign-in and for the Connect slicer page. ``user`` needs its groups loaded.
    The reason is for the log; it never carries the code.
    """
    from backend.app.core import printer_scope

    needed = needed_permissions(mode, target_printer_id)
    if needed is None:
        return f"no personal codes in {mode} mode"
    if not user.is_active:
        return "account disabled"
    if not user.has_all_permissions(*needed):
        return f"needs {', '.join(needed)}"
    if target_printer_id is not None and not printer_scope.allows(
        await printer_scope.user_scope(db, user), target_printer_id
    ):
        return f"printer {target_printer_id} is outside their printers"
    return None


async def _user_with_groups(db: AsyncSession, **where) -> User | None:
    clauses = [getattr(User, column) == value for column, value in where.items()]
    return (
        await db.execute(
            select(User).where(*clauses).options(selectinload(User.groups)).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def sign_in(db: AsyncSession, code: str, *, mode: str | None, target_printer_id: int | None) -> Sender | None:
    """The person a sign-in with ``code`` stands for, or None to refuse it."""
    if needed_permissions(mode, target_printer_id) is None or len(code) != CODE_LENGTH or not code.isdigit():
        return None
    user = await _user_with_groups(db, slicer_access_code=code)
    if user is None:
        return None
    reason = await refusal(db, user, mode=mode, target_printer_id=target_printer_id)
    if reason is not None:
        logger.info("Virtual printer sign-in refused for user %s: %s", user.id, reason)
        return None
    return Sender(capture_account(user, independent=True), code)


async def current_sender(
    db: AsyncSession,
    sender: Sender,
    *,
    mode: str | None,
    target_printer_id: int | None,
    placed_on: int | None = None,
) -> User:
    """The sender again, on the session that is about to write their upload; raises SenderRefused.

    The code is a long-lived credential of the person, so what the sign-in found is read once more
    where the file and the jobs are written: the account guard first (the publication's first lock,
    as for every delayed writer), then the same rule as the sign-in, and the code they signed in
    with must still be theirs. ``placed_on`` is the printer a job's queue belongs to when it is not
    the target (no target, or the target could not take it): picked among the person's printers on
    an earlier session, so asked again here.
    """
    from fastapi import HTTPException

    from backend.app.core import printer_scope

    try:
        await guard_accounts(db, [sender.account])
    except HTTPException as exc:
        raise SenderRefused(f"user {sender.user_id}: account changed") from exc
    user = await _user_with_groups(db, id=sender.user_id)
    if user is None or user.account_identity != sender.account.account_identity:
        raise SenderRefused(f"user {sender.user_id}: account changed")
    if user.slicer_access_code != sender.code:
        raise SenderRefused(f"user {sender.user_id}: access code replaced")
    reason = await refusal(db, user, mode=mode, target_printer_id=target_printer_id)
    if reason is not None:
        raise SenderRefused(f"user {sender.user_id}: {reason}")
    if (
        placed_on is not None
        and placed_on != target_printer_id
        and not printer_scope.allows(await printer_scope.user_scope(db, user), placed_on)
    ):
        raise SenderRefused(f"user {sender.user_id}: printer {placed_on} is outside their printers")
    return user


async def holds(db: AsyncSession, sender: Sender, *, mode: str | None, target_printer_id: int | None) -> bool:
    """Whether what ``sender`` signed in as still holds: the same account, the same code, the one rule.

    For a connection that stays open after its sign-in (the slicer's MQTT session, which receives the
    printer's live status): asked again while it lives, and a False closes it. Read only, so no
    account guard; :func:`current_sender` is the check where something is written.
    """
    user = await _user_with_groups(db, id=sender.user_id)
    if (
        user is None
        or user.account_identity != sender.account.account_identity
        or user.slicer_access_code != sender.code
    ):
        return False
    return await refusal(db, user, mode=mode, target_printer_id=target_printer_id) is None


@dataclass(frozen=True)
class OwnFiles:
    """Which library file an upload through a virtual printer may become (``find_reusable_row``).

    Only a file of the same owner: a personal code's upload is one of the person's files, so it may
    become one they already have -- and only one they may still read. The virtual printer's own code
    stands for no person, so its upload becomes only a file of no person, never somebody's own.
    """

    access: LibraryReadAccess
    owner_id: int | None

    def allows(self, row) -> bool:
        return getattr(row, "created_by_id", None) == self.owner_id and self.access.allows(row)


async def reuse_access(db: AsyncSession, sender: Sender | None) -> OwnFiles:
    """:class:`OwnFiles` for an upload signed in by ``sender`` (None: the virtual printer's code)."""
    from backend.app.services.library_ingest import LibraryReadAccess, read_access

    if sender is None:
        return OwnFiles(LibraryReadAccess("all"), None)
    return OwnFiles(await read_access(db, user_id=sender.user_id), sender.user_id)


async def upload_folder_id(db: AsyncSession, user: User, folder_id: int | None) -> int | None:
    """Where a personal code's upload goes: the virtual printer's folder, or the root.

    The upload is the person's file, so it goes only where the folder rule of every library door
    (``library_folder_access``) lets the person put one: their own folder, a shared one, or any when
    they see every file. A file of theirs in someone's private folder would show them that folder.
    """
    from backend.app.services.library_folder_access import FolderActor, result_folder_id
    from backend.app.services.library_ingest import read_access

    access = await read_access(db, user_id=user.id)
    return await result_folder_id(db, folder_id, FolderActor(user, access.scope == "all"))


async def may_control_printer(db: AsyncSession, sender: Sender, printer_id: int) -> bool:
    """Whether the sender may send commands (stop, pause, G-code, AMS) to the printer now.

    For a slicer signed in to a virtual printer with a personal code: its commands reach the real
    printer only with ``printers:control`` on that printer. Sending files does not include them.
    """
    from backend.app.core import printer_scope

    user = await _user_with_groups(db, id=sender.user_id)
    if (
        user is None
        or user.account_identity != sender.account.account_identity
        or user.slicer_access_code != sender.code
        or not user.is_active
        or not user.has_permission(Permission.PRINTERS_CONTROL.value)
    ):
        return False
    return printer_scope.allows(await printer_scope.user_scope(db, user), printer_id)


async def camera_codes(db: AsyncSession, printer_id: int) -> list[tuple[str, int]]:
    """``(code, user id)`` of everyone who may watch printer ``printer_id``'s camera now.

    For the slicer's camera view through a virtual printer (upstream 3711fa42a): the account must
    be active, hold ``camera:view`` and reach the printer. The virtual printer sends them to the
    camera worker's bridge with its lease and at least once a minute after.
    """
    from backend.app.core import printer_scope

    users = (
        (
            await db.execute(
                select(User)
                .where(User.slicer_access_code.is_not(None), User.is_active.is_(True))
                .options(selectinload(User.groups))
            )
        )
        .scalars()
        .all()
    )
    allowed: list[tuple[str, int]] = []
    for user in users:
        if not user.slicer_access_code or not user.has_permission(Permission.CAMERA_VIEW.value):
            continue
        if printer_scope.allows(await printer_scope.user_scope(db, user), printer_id):
            allowed.append((user.slicer_access_code, user.id))
    return allowed
