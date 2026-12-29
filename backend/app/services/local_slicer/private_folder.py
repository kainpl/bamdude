"""The folder the slicing services work in, which nobody else on the computer may change.

The Windows installer lets every user of the computer change BamDude's data folder, while its service works there with
the system's rights. A link put in the way would make the service delete or write somewhere else, and a file put there
would be believed. So the services' folder does not inherit those rights, and one that does is not used.

Only this folder is judged, not the ones above: who can put another data folder in BamDude's place has its database
and accounts already, and that is the installer's to close.
"""

from __future__ import annotations

import logging
import os
import secrets
import stat
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

#: Both slicers start at once, each in its thread, and share the folder.
_one_at_a_time = threading.Lock()


def changeable_by(folder: Path) -> str | None:
    """Who but this account, the system and administrators may change ``folder``; None when nobody."""
    if os.name == "nt":
        from backend.app.services.local_slicer import windows_acl

        return windows_acl.changeable_by(folder)
    try:
        info = os.lstat(folder)
    except OSError as exc:
        return str(exc)
    if not stat.S_ISDIR(info.st_mode):
        return "it is not a folder"
    if info.st_uid not in (0, os.geteuid()):
        return f"user {info.st_uid}"
    return "other users" if info.st_mode & 0o022 else None


def private_folder(path: Path) -> Path:
    """Make ``path``, or take it when it is private already; anything else in its place is moved aside, never opened."""
    with _one_at_a_time:
        return _private(path)


def _private(path: Path) -> Path:
    if os.path.lexists(path):
        who = changeable_by(path)
        if who is None:
            return path
        aside = path.with_name(f"{path.name}.{secrets.token_hex(4)}")
        os.rename(path, aside)
        logger.warning("%s could be changed by %s; it was set aside as %s and made anew", path, who, aside.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.mkdir(path, 0o700)  # on Windows too: Python writes the access list with the folder (3.12.4 and later)
    if (who := changeable_by(path)) is not None:
        raise OSError(f"{path} cannot be closed to the computer's other users: {who}")
    return path
