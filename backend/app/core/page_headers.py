"""The security headers of the page, for the farm and for its copy in BamDude Cloud.

The cloud serves the page of a released version itself (``scripts/page_fingerprint.py`` prints these for it), and
the browser has to hold that copy to the same rules as the farm's own.

Standard library only: the script runs it without the rest of BamDude.

- ``script-src 'self'``: the guard against a foreign script. Inline ones are not allowed; the service worker is
  registered by ``/sw-register.js``.
- ``style-src 'unsafe-inline'``: React and several UI libraries write inline styles at runtime.
- ``connect-src ws: wss:``: Safari historically does not take ``'self'`` for WebSockets, hence the schemes.
- ``img-src`` / ``media-src`` take ``data:`` / ``blob:`` for base64 thumbnails and timelapse previews.
- ``frame-src http: https:``: Spoolman and the links of the sidebar are embedded, and a self-hosted one usually runs
  on plain http in the LAN (upstream #1054). Who may embed BamDude is ``frame-ancestors``.
"""


def page_headers(
    *, nonce: str | None, frame_ancestors: str, trusted_frames: bool = False, https: bool = True
) -> dict[str, str]:
    """``frame_ancestors`` is the directive, its semicolon included; ``trusted_frames`` says it names foreign origins:
    ``X-Frame-Options`` cannot, so it is left out then."""
    script = "'self'" + (f" 'nonce-{nonce}'" if nonce else "")
    headers = {"X-Content-Type-Options": "nosniff"}
    if not trusted_frames:
        headers["X-Frame-Options"] = "SAMEORIGIN"
    headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        f"script-src {script}; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' blob:; "
        "connect-src 'self' ws: wss:; "
        "font-src 'self' data:; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-src 'self' http: https:; " + frame_ancestors
    )
    if https:
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return headers
