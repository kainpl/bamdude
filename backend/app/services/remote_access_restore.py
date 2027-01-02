"""A full ZIP restore never opens a farm from afar by itself.

The restored database may be an old copy, or another farm's: the address and the package were given to the farm
it came from. So in the copy that replaces the database the access is off, and the administrators are told of it
on the first start (``restore_notice``). The sessions end with every other (``stage_restore_invalidation``).
The move from SQLite to PostgreSQL changes nothing: it is the same farm.
"""

import logging
import sqlite3
from pathlib import Path

from backend.app.core.schema_repair_state import PREFIX
from backend.app.services import restore_notice

logger = logging.getLogger(__name__)

EVENT = "remote_access_restore_off"
MARKER = PREFIX + EVENT


def close_in_prepared_copy(path: Path) -> str | None:
    """In the prepared SQLite copy (a file, in a worker thread): on -> off and a marker, whose id is returned."""
    conn = sqlite3.connect(path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(cloud_link)")}
        if "remote_enabled" not in columns:
            return None
        if conn.execute("SELECT 1 FROM cloud_link WHERE remote_enabled").fetchone() is None:
            return None
        with conn:
            conn.execute("UPDATE cloud_link SET remote_enabled = 0, remote_off_reason = NULL")
            operation = restore_notice.leave(conn, MARKER)
        logger.info("Restore: the restored farm is not open from afar until a person opens it")
        return operation
    finally:
        conn.close()


async def deliver_restore_notice(session_factory=None, *, wait: float = restore_notice.TEMPLATE_WAIT_SECONDS) -> bool:
    """The first start of a restored database: tell every administrator. Whether a notice was delivered."""
    return await restore_notice.deliver(
        MARKER, EVENT, url="/settings?tab=network", session_factory=session_factory, wait=wait
    )
