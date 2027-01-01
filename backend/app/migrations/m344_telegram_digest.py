"""Optional Telegram summaries. Existing recipients keep the full event list and no new financial data.

Only the latest summary's event pages belong to a chat, with no new history or cleanup job.
"""

from backend.app.migrations.helpers import add_column, json_column_type

version = 344
name = "telegram_digest"


async def upgrade(conn):
    await add_column(conn, "telegram_chats", "digest_format VARCHAR(16) NOT NULL DEFAULT 'full'")
    await add_column(conn, "telegram_chats", "digest_finance BOOLEAN NOT NULL DEFAULT 0")
    await add_column(conn, "telegram_chats", f"digest_details {json_column_type()}")
