"""The level of the count an app reports on its sidebar link (owner 2026-12-11).

An app's count on its sidebar link (m267) now says what it counts: plain work (``info``), something
to look at (``warning``) or something wrong (``error``) – the levels the same app's messages carry
(``POST /notifications/external-message``). The sidebar colours the count by it: green, yellow, red.
Upstream's report (``url`` and ``count``) names no level; that is ``info``.

``level VARCHAR(8) NOT NULL DEFAULT 'info'``: a count already reported is ``info``, and the server
default is the model's, so a fresh install, a migrated and an imported database carry one column.
"""

from backend.app.migrations.helpers import add_column, table_exists

version = 291
name = "external_link_badge_level"


async def upgrade(conn):
    if await table_exists(conn, "external_link_badges"):
        await add_column(conn, "external_link_badges", "level VARCHAR(8) NOT NULL DEFAULT 'info'")
