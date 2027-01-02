"""What a route answers to a request from afar, where its rights do not say it, or say too little.

A route is judged by the rights its gate asks for (``groups.NEEDS``) and by its row here. A row is asked besides
the rights, never instead of them: it can close a route further, never open one. A route with neither is refused,
and ``test_every_route_has_an_answer.py`` fails the build before that happens to anybody.

``/**`` closes a whole family, the routes to come included. Nothing is opened by a family.
"""

from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType

from backend.app.services.remote_access.groups import Need, do, see


class Verdict(Enum):
    OPEN = "open"
    NEVER = "never"


OPEN, NEVER = Verdict.OPEN, Verdict.NEVER

Answer = Need | Verdict

_ROWS: tuple[tuple[Answer, str], ...] = (
    # Signing in and out, and what the page asks for before and right after it.
    (
        OPEN,
        """
        GET /auth/status
        POST /auth/login
        POST /auth/refresh
        GET /auth/me
        POST /auth/logout
        POST /auth/media-token
        POST /auth/ws-token
        GET /auth/advanced-auth/status
        GET /auth/ldap/status
        POST /auth/2fa/email/send
        POST /auth/2fa/verify
        GET /auth/2fa/status
        GET /auth/oidc/providers
        GET /auth/oidc/providers/{provider_id}/icon
        GET /auth/oidc/authorize/{provider_id}
        GET /auth/oidc/callback
        POST /auth/oidc/exchange
        GET /auth/oidc/links
        WEBSOCKET /ws
        """,
    ),
    # A person's own: their inbox, how the page looks to them.
    (
        OPEN,
        """
        POST /inbox/read-all
        POST /inbox/{item_id}/read
        PUT /inbox/subscriptions
        DELETE /inbox/{item_id}
        DELETE /inbox/
        GET /settings/ui-preferences
        GET /settings/default-sidebar-order
        """,
    ),
    # Reading with a body, and reading that anybody signed in may do.
    (
        OPEN,
        """
        GET /updates/version
        GET /macros/meta
        GET /macros/swap-profiles
        GET /inventory/colors/map
        GET /inventory/colors/by-material
        GET /external-links/{link_id}/icon
        GET /settings/check-ffmpeg
        GET /system/farm-startup
        GET /system/print-state-issues
        POST /system/printers/{printer_id}/print-state/preview
        GET /system/printers/{printer_id}/print-state/history
        POST /printers/{printer_id}/refresh-status
        POST /printers/{printer_id}/calibration/history/refresh
        POST /auto-queue/printer-routing-preview
        POST /makerworld/resolve
        POST /makerworld/library-status
        POST /notification-templates/preview
        POST /firmware/batch/preview
        POST /library/files/parts-preview
        """,
    ),
    (
        do("print"),
        """
        POST /system/farm-startup/resume
        POST /system/printers/{printer_id}/print-state/apply
        """,
    ),
    (
        see("camera"),
        """
        POST /printers/camera/stream-token
        POST /printers/{printer_id}/camera/stop
        POST /printers/{printer_id}/camera/diagnose
        POST /cameras/{camera_id}/stop
        GET /obico/cached-frame/{nonce}
        """,
    ),
    (see("archive"), "GET /notifications/photos/{filename}"),
    # A file that leaves the farm. What a page reads to draw a model is the file too, so the plain download of one
    # file goes by its own right: closing it would close looking at it.
    (
        do("files"),
        """
        GET /archives/export
        POST /archives/export/link
        GET /archives/export/dl/{grant}/{filename}
        POST /archives/{archive_id}/slicer-token
        GET /archives/{archive_id}/dl/{token}/{filename}
        POST /archives/{archive_id}/source-slicer-token
        GET /archives/{archive_id}/source-dl/{token}/{filename}
        POST /archives/{archive_id}/media-download-jobs
        DELETE /archives/{archive_id}/media-download-jobs/{job_id}
        POST /archives/{archive_id}/media-download-jobs/{job_id}/download-token
        GET /archives/{archive_id}/media-download-jobs/{job_id}/artifact
        GET /media-downloads/{grant}/{filename}
        GET /inventory/spools/export
        POST /inventory/spools/export/link
        GET /inventory/spools/export/dl/{grant}/{filename}
        GET /products/{product_id}/export
        POST /library/files/{file_id}/slicer-token
        GET /library/files/{file_id}/dl/{token}/{filename}
        GET /library/files/{file_id}/card-download/{zip_path:path}
        GET /printers/{printer_id}/mqtt-recording/download
        POST /support/bundle-jobs
        DELETE /support/bundle-jobs/{job_id}
        POST /support/bundle-jobs/{job_id}/download-token
        GET /support/bundle
        GET /support/logs/download
        GET /support/log-archives/{filename}/download
        """,
    ),
    (
        do("spools"),
        """
        POST /filament-families/sync
        POST /inventory/labels
        POST /inventory/labels/png
        POST /spoolman/labels
        POST /spoolman/labels/png
        """,
    ),
    (
        see("spools"),
        """
        POST /cloud/filament-info
        POST /label-templates/preview
        POST /label-templates/sheets/check
        POST /label-templates/sheets/preview
        """,
    ),
    (
        do("workshop"),
        """
        POST /order-labels
        POST /order-labels/png
        POST /order-labels/jobs
        PUT /projects/{project_id}/lines/{line_id}/configuration
        PUT /drukarmy/settings
        POST /drukarmy/requests/{request_id}/take
        POST /drukarmy/takes/{take_id}/order
        POST /drukarmy/takes/{take_id}/refuse
        POST /drukarmy/orders/{project_id}/files
        POST /drukarmy/orders/{project_id}/read
        POST /drukarmy/orders/{project_id}/restore
        POST /drukarmy/orders/{project_id}/file-changes
        """,
    ),
    (
        see("workshop"),
        """
        POST /order-labels/jobs/preview
        POST /projects/{project_id}/plan/forecast-preview
        POST /projects/{project_id}/plan/filament-preview
        POST /products/{product_id}/combination
        POST /stock/suggest
        """,
    ),
    (
        do("settings"),
        """
        POST /settings/electricity-price
        POST /cloud/settings
        PUT /cloud/settings/{setting_id}
        DELETE /cloud/settings/{setting_id}
        POST /filament-families/{filament_id}/push
        POST /filament-families/{filament_id}/push-resolve
        POST /bug-report/submit
        """,
    ),
    # People and sign-in.
    (
        NEVER,
        """
        POST /auth/setup
        POST /auth/advanced-auth/enable
        POST /auth/advanced-auth/disable
        POST /auth/forgot-password
        POST /auth/forgot-password/confirm
        POST /auth/reset-password
        POST /users/me/change-password
        POST /auth/2fa/totp/**
        POST /auth/2fa/email/enable
        POST /auth/2fa/email/enable/confirm
        POST /auth/2fa/email/disable
        DELETE /auth/2fa/**
        DELETE /auth/oidc/links/{provider_id}
        * /auth/oidc/providers/all
        POST /auth/oidc/providers
        PUT /auth/oidc/providers/**
        DELETE /auth/oidc/providers/**
        * /auth/smtp/**
        * /auth/smtp
        POST /auth/ldap/test
        * /auth/ldap/search
        GET /auth/encryption-status
        POST /auth/tokens
        DELETE /auth/tokens/**
        """,
    ),
    # Backups and restoring from them.
    (
        NEVER,
        """
        * /git-backup/**
        * /local-backup/**
        GET /settings/backup
        POST /settings/restore
        POST /settings/reset
        """,
    ),
    # Addresses and secrets of what the farm is connected to, and whatever makes the server call an address.
    (
        NEVER,
        """
        POST /cloud/login
        POST /cloud/verify
        POST /cloud/token
        POST /cloud/logout
        POST /orca-cloud/device/**
        POST /orca-cloud/logout
        POST /threedfp/device/**
        POST /threedfp/disconnect
        POST /drukarmy/device/**
        POST /drukarmy/disconnect
        POST /drukarmy/sync/resume
        POST /kotushkin/device/**
        POST /kotushkin/disconnect
        PUT /nova-poshta/key
        DELETE /nova-poshta/key
        PUT /model-sources/manyfold/connection
        POST /model-sources/manyfold/connection/test
        PUT /settings/spoolman
        POST /spoolman/connect
        POST /spoolman/disconnect
        POST /spoolman/inventory/usage/source/**
        POST /obico/test-connection
        POST /octoeverywhere/test-connection
        POST /cameras/
        PATCH /cameras/{camera_id}
        POST /cameras/test
        POST /cameras/{camera_id}/test
        POST /printers/{printer_id}/camera/external/test
        POST /printers/{printer_id}/wled/**
        POST /smart-plugs/discover/**
        GET /smart-plugs/discover/**
        POST /smart-plugs/test-connection
        POST /smart-plugs/ha/test-connection
        POST /smart-plugs/rest/test-connection
        POST /library/folders/external
        POST /telegram/**
        PUT /telegram/**
        DELETE /telegram/**
        PUT /settings/virtual-printer
        POST /virtual-printers
        PUT /virtual-printers/{vp_id}
        DELETE /virtual-printers/{vp_id}
        * /virtual-printers/my-access-code
        GET /virtual-printers/connect-info
        GET /virtual-printers/ca-certificate
        GET /virtual-printers/ca-certificate/**
        """,
    ),
    # Doors for programs and screens on the farm's own network.
    (
        NEVER,
        """
        * /connector/**
        * /camwall/**
        * /monitor/**
        * /webhook/**
        GET /metrics
        GET /overlay-branding/logo
        GET /printers/{printer_id}/overlay-status
        POST /notifications/external-message
        PUT /external-links/badge
        """,
    ),
    # The pairing itself.
    (NEVER, "* /cloud-link/**"),
)

API = "/api/v1"

# What shuts the access is open from afar too, to whoever may do it at home: it takes nothing but the way in.
SHUTTING = frozenset({("POST", API + "/cloud-link/remote/disable"), ("POST", API + "/cloud-link/remote/end-sessions")})

# The page itself: the same files for everybody, with nothing of the farm's in them.
PAGE = frozenset({"/", "/manifest.json", "/favicon.ico", "/sw.js", "/sw-register.js"})
# It answers an address of a page with ``index.html``, and an address of the API that is not there with 404.
_ANY_OTHER = "/{full_path:path}"

# A camera's live video. Its pictures come from afar, the video does not: it would fill the tunnel.
LIVE_VIDEO = frozenset({"/printers/{printer_id}/camera/stream", "/cameras/{camera_id}/stream"})


def _expand() -> tuple[dict[tuple[str, str], Answer], tuple[tuple[str, str, Answer], ...]]:
    exact: dict[tuple[str, str], Answer] = {}
    families = []
    for answer, block in _ROWS:
        for line in block.split("\n"):
            if not line.strip():
                continue
            method, path = line.split()
            path = API + path
            if path.endswith("/**"):
                assert answer is NEVER, f"a family may only be closed: {line.strip()}"
                families.append((method, path.removesuffix("**"), answer))
                continue
            assert (method, path) not in exact, f"a route is named twice: {line.strip()}"
            exact[method, path] = answer
    return exact, tuple(families)


_exact, FAMILIES = _expand()
TABLE: Mapping[tuple[str, str], Answer] = MappingProxyType(_exact)


def row_of(method: str, path: str) -> Answer | None:
    """The row of a route: the strictest when both its own and its family's are there."""
    if (method, path) in SHUTTING:
        return OPEN
    if path in PAGE or path == _ANY_OTHER:
        return OPEN
    for named, family, answer in FAMILIES:
        if named in ("*", method) and path.startswith(family):
            return answer
    return TABLE.get((method, path)) or TABLE.get(("*", path))
