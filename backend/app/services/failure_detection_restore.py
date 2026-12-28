"""A full ZIP restore never starts sending frames to OctoEverywhere's cloud on its own.

The restored database may come from another farm or another time. If it had OctoEverywhere on,
``octoeverywhere_enabled`` becomes ``false`` in the copy that replaces the database -- before the
first start that could inspect a print -- and a private marker names this restore, for the first start
to tell the administrators (``restore_notice``). The key, the list and the other OctoEverywhere
settings stay; Obico and everything else restore as they are. Only the ZIP restore route calls
``turn_off_in_prepared_copy``: the SQLite -> PostgreSQL move keeps the setting as it is.
"""

import logging
import sqlite3
from pathlib import Path

from backend.app.core.schema_repair_state import PREFIX
from backend.app.services import restore_notice

logger = logging.getLogger(__name__)

MARKER = PREFIX + "octoeverywhere_restore_off"
EVENT = "octoeverywhere_restore_off"


def turn_off_in_prepared_copy(path: Path) -> str | None:
    """In the prepared SQLite copy: OctoEverywhere on -> off, plus a marker. Returns the marker's id.

    A file in a worker thread (``_file_work``), before the copy replaces the database or is loaded
    into PostgreSQL in the restore's one transaction. Read as the settings reader reads a bool:
    ``"true"`` in any case is on.
    """
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = 'octoeverywhere_enabled'").fetchone()
        if row is None or (row[0] or "").strip().lower() != "true":
            return None
        with conn:
            conn.execute("UPDATE settings SET value = 'false' WHERE key = 'octoeverywhere_enabled'")
            operation = restore_notice.leave(conn, MARKER)
        logger.info("Restore: OctoEverywhere is off in the restored database until an administrator turns it on")
        return operation
    finally:
        conn.close()


async def deliver_restore_notice(session_factory=None, *, wait: float = restore_notice.TEMPLATE_WAIT_SECONDS) -> bool:
    """The first start of a restored database: tell every administrator. Whether a notice was delivered."""
    return await restore_notice.deliver(
        MARKER, EVENT, url="/settings?tab=failure-detection", session_factory=session_factory, wait=wait
    )
