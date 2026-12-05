"""A bug report's support pack, uploaded to the relay after the report (spec bug-report-survey-and-pack).

The report asks the relay for a one-time upload key; the farm builds the pack
(sanitized support info and the last 24 hours of log) and uploads it in the
background. These columns hold that upload's state and, until the pack is
received or the key expires, the key and the URL it is good for. Existing
reports had no pack: ``pack_status`` defaults to ``none``.

The reporter's contacts are deliberately NOT a column: they go to the relay and
nowhere else (the same rule m238 applied to the e-mail address).
"""

from backend.app.migrations.helpers import add_column

version = 284
name = "bug_report_pack"


async def upgrade(conn):
    await add_column(conn, "bug_reports", "pack_status VARCHAR(20) NOT NULL DEFAULT 'none'")
    await add_column(conn, "bug_reports", "pack_error VARCHAR(40)")
    await add_column(conn, "bug_reports", "pack_bytes BIGINT")
    await add_column(conn, "bug_reports", "pack_upload_url VARCHAR(500)")
    await add_column(conn, "bug_reports", "pack_token VARCHAR(100)")
    await add_column(conn, "bug_reports", "pack_token_expires_at DATETIME")
