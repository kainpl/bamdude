"""Adapt the existing key/owner ceiling into a request-local scalar snapshot."""

from fastapi import HTTPException
from starlette.requests import Request

from backend.app.core.auth import (
    _APIKEY_SCOPE_BY_PERMISSION,
    APIKeyValidationFailure,
    authorize_api_key,
    is_api_key_token,
    resolve_api_key_authority,
)
from backend.app.core.permissions import Permission
from backend.app.mcp_server.contracts import DiagnosticAccess
from backend.app.services.queue_sources import current_epoch


def credential(scope) -> str:
    values: list[str] = []
    for name, value in scope["headers"]:
        if name.lower() == b"authorization":
            parts = value.decode("latin-1").split()
            if len(parts) != 2 or parts[0].lower() != "bearer":
                raise HTTPException(401)
            values.append(parts[1])
        elif name.lower() == b"x-api-key":
            values.append(value.decode("latin-1"))
    if not values or any(value != values[0] for value in values):
        raise HTTPException(401)
    if not is_api_key_token(values[0]):
        raise HTTPException(401)
    return values[0]


def key_permissions(authority) -> frozenset[str]:
    """What the key may exercise: each permission its own scope grants AND its owner holds (an
    administrator holds them all) — the REST gate's rule (``authorize_api_key``). The owner's
    rights alone would let a status-read key read customers, which its scope does not give."""
    return frozenset(
        perm.value
        for perm, scope in _APIKEY_SCOPE_BY_PERMISSION.items()
        if scope in authority.scope_flags and (authority.owner_is_admin or perm.value in authority.owner_permissions)
    )


async def authenticate(scope) -> DiagnosticAccess:
    token = credential(scope)
    epoch = current_epoch()
    try:
        authority = await resolve_api_key_authority(Request(scope), token)
    except APIKeyValidationFailure as exc:
        raise HTTPException(503 if exc.reason == "overloaded" else 401) from None
    if not authority.mcp_allowed or not authority.owner_required:
        raise HTTPException(403)
    # The authority already owns its short validation/last_used transaction.
    # Supplying it avoids opening another session or resolving a user twice.
    await authorize_api_key(None, authority.key, [Permission.PRINTERS_READ.value], authority=authority)
    if epoch != current_epoch():
        raise HTTPException(503)
    key, owner = authority.key, authority.owner
    # N62 D5: the key's printers are its own list ∩ its owner's scope, frozen with the access.
    from backend.app.core.database import async_session
    from backend.app.core.printer_scope import key_scope

    async with async_session() as db:
        printers = await key_scope(db, key, owner)
    return DiagnosticAccess(
        key_id=key.id,
        owner_id=owner.id,
        permissions=key_permissions(authority),
        # An administrator's reach is already in ``permissions``; ``is_admin`` would let every
        # check pass past the key's own scope.
        is_admin=False,
        printer_ids=printers,
        logs_allowed=authority.mcp_logs_allowed,
        epoch=epoch,
        key_identity=key.connector_identity,
        owner_identity=owner.account_identity,
        personal_allowed=authority.mcp_personal_allowed,
        camera_allowed=authority.mcp_camera_allowed,
    )
