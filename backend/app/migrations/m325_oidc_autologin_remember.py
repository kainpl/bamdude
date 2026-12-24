"""``oidc_providers.autologin_remember``: keep an autologin sign-in past the tab (upstream #4082).

The autologin redirect asked for a sign-in of this tab only, so a closed tab or PWA went through SSO
again. The choice belongs to the provider, like autologin itself (m096), and starts off: on a shared
computer a kept sign-in would be the next person's.
"""

from backend.app.migrations.helpers import add_column

version = 325
name = "oidc_autologin_remember"


async def upgrade(conn):
    await add_column(conn, "oidc_providers", "autologin_remember BOOLEAN NOT NULL DEFAULT 0")
