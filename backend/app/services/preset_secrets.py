"""A slicer preset's printer connection credentials, as a response shows them (upstream security #23).

A printer preset can carry the login of the printer it was made for (``printhost_*``; for a LAN
printer that is its access code) and a login inside one of its URLs. A response shows each as a
placeholder, and a preset sent back with the placeholder keeps the stored value.
"""

from __future__ import annotations

from typing import Any

from backend.app.core.logging_filters import redact_url_credentials

SECRET_PLACEHOLDER = "********"

#: The preset keys that hold a printer connection's credentials.
PRESET_SECRET_KEYS = frozenset({"printhost_apikey", "printhost_password", "printhost_user"})


def _mask_url_logins(value: Any) -> Any:
    if isinstance(value, str):
        return redact_url_credentials(value)
    if isinstance(value, list):
        return [_mask_url_logins(item) for item in value]
    return value


def mask_preset(content: Any) -> Any:
    """``content`` with its connection credentials as the placeholder and the logins in its URLs masked."""
    if not isinstance(content, dict):
        return content
    return {
        key: SECRET_PLACEHOLDER if key in PRESET_SECRET_KEYS and value else _mask_url_logins(value)
        for key, value in content.items()
    }


def unmask_preset(content: dict, stored: Any) -> dict:
    """``content`` sent back after :func:`mask_preset`: what still reads as the masked form of the stored
    value is the stored value again, so a preset read, edited and saved keeps its credentials."""
    if not isinstance(stored, dict):
        return content
    masked = mask_preset(stored)
    return {
        key: stored[key] if key in stored and masked[key] != stored[key] and value == masked[key] else value
        for key, value in content.items()
    }
