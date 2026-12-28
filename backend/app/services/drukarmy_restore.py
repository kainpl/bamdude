"""A restored copy does not talk to DrukArmy by itself (spec drukarmy-progress, §7).

A refresh token is good for one use, and DrukArmy closes a connection whose token comes twice. The
restored database may be an old copy of a farm that lives on: asking by itself, it would close that farm's
connections and send its own old numbers. So the full restore of a database with a connection leaves
:data:`HELD` in the copy, and ``drukarmy_sync`` asks nothing by itself until an administrator lets it go on.
The move from SQLite to PostgreSQL holds nothing: it is the same farm.
"""

import logging
import sqlite3
from pathlib import Path

from backend.app.core.schema_repair_state import PREFIX
from backend.app.services import restore_notice

logger = logging.getLogger(__name__)

HELD = "drukarmy_sync_held"
MARKER = PREFIX + HELD
EVENT = HELD


def hold_in_prepared_copy(path: Path) -> bool:
    """In the prepared SQLite copy (a file, in a worker thread): held, when anybody in it is connected."""
    conn = sqlite3.connect(path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
        if "drukarmy_refresh_token" not in columns:
            return False
        if conn.execute("SELECT 1 FROM users WHERE drukarmy_refresh_token IS NOT NULL").fetchone() is None:
            return False
        with conn:
            conn.execute("DELETE FROM settings WHERE key = ?", (HELD,))
            conn.execute("INSERT INTO settings (key, value) VALUES (?, 'true')", (HELD,))
            restore_notice.leave(conn, MARKER)
        logger.info("Restore: the restored database asks DrukArmy nothing by itself until an administrator lets it")
        return True
    finally:
        conn.close()


async def deliver_restore_notice(session_factory=None, *, wait: float = restore_notice.TEMPLATE_WAIT_SECONDS) -> bool:
    """The first start of a restored database: tell every administrator. Whether a notice was delivered."""
    return await restore_notice.deliver(
        MARKER, EVENT, url="/settings?tab=network#card-drukarmy", session_factory=session_factory, wait=wait
    )
