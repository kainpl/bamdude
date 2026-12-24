import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequirePermission, hash_password_async
from backend.app.core.auth_lifetime import AccountCapture, guard_accounts, validate_captured
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.api_key import APIKey
from backend.app.models.user import User
from backend.app.schemas.api_key import (
    APIKeyCreate,
    APIKeyCreateResponse,
    APIKeyResponse,
    APIKeyUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api-keys", tags=["api-keys"])


def _validate_mcp_scopes(
    access: bool, logs: bool, owner_user_id: int | None, personal: bool = False, camera: bool = False
) -> None:
    if access and owner_user_id is None:
        raise HTTPException(400, "MCP access requires an owning user")
    if logs and not access:
        raise HTTPException(400, "MCP log access requires MCP access")
    if personal and not access:
        raise HTTPException(400, "MCP personal data access requires MCP access")
    if camera and not access:
        raise HTTPException(400, "MCP camera access requires MCP access")


async def _lock_printer_scope(db: AsyncSession, printer_ids: list[int] | None) -> None:
    """Serialize explicit scope changes with deletion: printer targets before key writes."""
    from backend.app.services.sensor_target_lock import lock_sensor_target

    for printer_id in sorted(set(printer_ids or [])):
        if not await lock_sensor_target(db, "printers", printer_id):
            raise HTTPException(404, "Printer not found")


def _reject_cloud_without_owner(can_access_cloud: bool, owner_user_id: int | None) -> None:
    """Reject ``can_access_cloud=True`` on keys that have no owner.

    The cloud-token resolution path requires a user to spend the cloud token
    against. An ownerless key with the flag set would either silently fall
    through to "no auth" (and 401 the caller) or borrow whichever user the
    request impersonates next — both are surprising. The flag is therefore
    refused at the API boundary; routes that need to bypass auth (e.g. tests
    using API keys without a user context) should leave it False.
    """
    if can_access_cloud and owner_user_id is None:
        raise HTTPException(
            status_code=400,
            detail="can_access_cloud requires an owning user; create the key while authenticated as a user",
        )


@router.get("/", response_model=list[APIKeyResponse])
async def list_api_keys(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.API_KEYS_READ),
):
    """List all API keys (without full key values)."""
    result = await db.execute(select(APIKey).order_by(APIKey.created_at.desc()))
    return list(result.scalars().all())


@router.post("/", response_model=APIKeyCreateResponse)
async def create_api_key(
    data: APIKeyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.API_KEYS_CREATE),
):
    """Create a new API key.

    IMPORTANT: The full API key is only returned in this response.
    Store it securely - it cannot be retrieved again.

    Stamps ``user_id`` from the authenticated user so cloud-aware endpoints
    can look up the owner's per-user Bambu Cloud token. API-key-authenticated
    callers cannot mint another key; every new key has an authenticated owner.
    """
    if current_user is None or not getattr(current_user, "_auth_capture", None):
        raise HTTPException(403, "A signed-in owning user is required")
    captured = current_user._auth_capture
    owner_user_id = current_user.id
    _reject_cloud_without_owner(data.can_access_cloud, owner_user_id)
    _validate_mcp_scopes(
        data.can_access_mcp,
        data.can_read_mcp_logs,
        owner_user_id,
        data.can_read_mcp_personal,
        data.can_read_mcp_camera,
    )

    # Generate the key
    full_key = "bd_" + secrets.token_urlsafe(32)
    key_hash = await hash_password_async(full_key)
    key_prefix = full_key[:8] + "..."
    proof = await guard_accounts(db, [captured])
    principal = await validate_captured(
        db, captured, required_permissions=(Permission.API_KEYS_CREATE.value,), proof=proof
    )
    await _lock_printer_scope(db, data.printer_ids)

    api_key = APIKey(
        name=data.name,
        key_hash=key_hash,
        key_prefix=key_prefix,
        user_id=owner_user_id,
        owner_identity=principal.user.account_identity,
        contract_version=1,
        can_queue=data.can_queue,
        can_control_printer=data.can_control_printer,
        can_read_status=data.can_read_status,
        can_access_cloud=data.can_access_cloud,
        can_access_mcp=data.can_access_mcp,
        can_read_mcp_logs=data.can_read_mcp_logs,
        can_read_mcp_personal=data.can_read_mcp_personal,
        can_read_mcp_camera=data.can_read_mcp_camera,
        can_update_energy_cost=data.can_update_energy_cost,
        can_send_notifications=data.can_send_notifications,
        can_manage_library=data.can_manage_library,
        can_manage_inventory=data.can_manage_inventory,
        can_manage_maintenance=data.can_manage_maintenance,
        can_manage_archives=data.can_manage_archives,
        can_manage_projects=data.can_manage_projects,
        can_print_labels=data.can_print_labels,
        printer_ids=data.printer_ids,
        expires_at=data.expires_at,
    )
    db.add(api_key)
    await db.flush()
    await db.refresh(api_key)
    # Explicit commit so the row is visible to follow-up requests in tests
    # whose db dep override doesn't auto-commit at request boundary. Production
    # ``get_db`` would commit at request end anyway; calling here makes the
    # second commit a no-op.
    await db.commit()

    # Return with full key (only time it's shown)
    return APIKeyCreateResponse(
        id=api_key.id,
        name=api_key.name,
        key_prefix=api_key.key_prefix,
        user_id=api_key.user_id,
        key=full_key,  # Only returned on creation
        contract_version=api_key.contract_version,
        retired_at=api_key.retired_at,
        retired_reason=api_key.retired_reason,
        can_queue=api_key.can_queue,
        can_control_printer=api_key.can_control_printer,
        can_read_status=api_key.can_read_status,
        can_access_cloud=api_key.can_access_cloud,
        can_access_mcp=api_key.can_access_mcp,
        can_read_mcp_logs=api_key.can_read_mcp_logs,
        can_read_mcp_personal=api_key.can_read_mcp_personal,
        can_update_energy_cost=api_key.can_update_energy_cost,
        can_send_notifications=api_key.can_send_notifications,
        can_manage_library=api_key.can_manage_library,
        can_manage_inventory=api_key.can_manage_inventory,
        can_manage_maintenance=api_key.can_manage_maintenance,
        can_manage_archives=api_key.can_manage_archives,
        can_manage_projects=api_key.can_manage_projects,
        can_print_labels=api_key.can_print_labels,
        printer_ids=api_key.printer_ids,
        enabled=api_key.enabled,
        last_used=api_key.last_used,
        created_at=api_key.created_at,
        expires_at=api_key.expires_at,
    )


@router.get("/{key_id}", response_model=APIKeyResponse)
async def get_api_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.API_KEYS_READ),
):
    """Get an API key by ID."""
    result = await db.execute(select(APIKey).where(APIKey.id == key_id))
    api_key = result.scalar_one_or_none()

    if not api_key:
        raise HTTPException(status_code=404, detail="API key not found")

    return api_key


@router.patch("/{key_id}", response_model=APIKeyResponse)
async def update_api_key(
    key_id: int,
    data: APIKeyUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.API_KEYS_UPDATE),
):
    """Update an API key."""
    result = await db.execute(select(APIKey).where(APIKey.id == key_id))
    api_key = result.scalar_one_or_none()

    if not api_key:
        raise HTTPException(status_code=404, detail="API key not found")

    captures = [current_user._auth_capture]
    # Retired/orphan metadata remains manageable; no operation can restore its
    # secret. Live credentials additionally hold their owner's lifetime guard.
    if api_key.owner_identity and not (api_key.retired_at or api_key.retired_reason):
        owner = await db.scalar(select(User).where(User.account_identity == api_key.owner_identity))
        if owner is not None:
            captures.append(AccountCapture(api_key.owner_identity, None, api_key.user_id or 0))
    proof = await guard_accounts(db, captures, require_active=False)
    await validate_captured(
        db, current_user._auth_capture, required_permissions=(Permission.API_KEYS_UPDATE.value,), proof=proof
    )
    identity = api_key.connector_identity
    api_key = (
        await db.execute(
            select(APIKey)
            .where(APIKey.id == key_id, APIKey.connector_identity == identity)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(404, "API key not found")
    if api_key.retired_at is not None or api_key.retired_reason is not None:
        if data.enabled is True or data.expires_at is not None:
            raise HTTPException(400, "Retired credentials require a new key")

    # Update fields if provided
    if "printer_ids" in data.model_fields_set:
        await _lock_printer_scope(db, data.printer_ids)
    mcp_access = api_key.can_access_mcp if data.can_access_mcp is None else data.can_access_mcp
    mcp_logs = api_key.can_read_mcp_logs if data.can_read_mcp_logs is None else data.can_read_mcp_logs
    mcp_personal = api_key.can_read_mcp_personal if data.can_read_mcp_personal is None else data.can_read_mcp_personal
    mcp_camera = api_key.can_read_mcp_camera if data.can_read_mcp_camera is None else data.can_read_mcp_camera
    if data.can_access_mcp is False and data.can_read_mcp_logs is not True:
        mcp_logs = False
    if data.can_access_mcp is False and data.can_read_mcp_personal is not True:
        mcp_personal = False
    if data.can_access_mcp is False and data.can_read_mcp_camera is not True:
        mcp_camera = False
    _validate_mcp_scopes(mcp_access, mcp_logs, api_key.user_id, mcp_personal, mcp_camera)
    api_key.can_access_mcp = mcp_access
    api_key.can_read_mcp_logs = mcp_logs
    api_key.can_read_mcp_personal = mcp_personal
    api_key.can_read_mcp_camera = mcp_camera
    if data.name is not None:
        api_key.name = data.name
    if data.can_queue is not None:
        api_key.can_queue = data.can_queue
    if data.can_control_printer is not None:
        api_key.can_control_printer = data.can_control_printer
    if data.can_read_status is not None:
        api_key.can_read_status = data.can_read_status
    if data.can_access_cloud is not None:
        # Cloud access requires an owner — same invariant as create, enforced
        # here so a legacy ownerless key can't be promoted post-hoc.
        _reject_cloud_without_owner(data.can_access_cloud, api_key.user_id)
        api_key.can_access_cloud = data.can_access_cloud
    if data.can_update_energy_cost is not None:
        api_key.can_update_energy_cost = data.can_update_energy_cost
    if data.can_send_notifications is not None:
        api_key.can_send_notifications = data.can_send_notifications
    if data.can_manage_library is not None:
        api_key.can_manage_library = data.can_manage_library
    if data.can_manage_inventory is not None:
        api_key.can_manage_inventory = data.can_manage_inventory
    if data.can_manage_maintenance is not None:
        api_key.can_manage_maintenance = data.can_manage_maintenance
    if data.can_manage_archives is not None:
        api_key.can_manage_archives = data.can_manage_archives
    if data.can_manage_projects is not None:
        api_key.can_manage_projects = data.can_manage_projects
    if data.can_print_labels is not None:
        api_key.can_print_labels = data.can_print_labels
    if "printer_ids" in data.model_fields_set:
        api_key.printer_ids = data.printer_ids
    if data.enabled is not None:
        api_key.enabled = data.enabled
    if data.expires_at is not None:
        api_key.expires_at = data.expires_at

    await db.flush()
    await db.refresh(api_key)
    await db.commit()

    return api_key


@router.delete("/{key_id}")
async def delete_api_key(
    key_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.API_KEYS_DELETE),
):
    """Delete (revoke) an API key."""
    result = await db.execute(select(APIKey).where(APIKey.id == key_id))
    api_key = result.scalar_one_or_none()

    if not api_key:
        raise HTTPException(status_code=404, detail="API key not found")

    captures = [current_user._auth_capture]
    # Retired/orphan metadata remains manageable; no operation can restore its
    # secret. Live credentials additionally hold their owner's lifetime guard.
    if api_key.owner_identity and not (api_key.retired_at or api_key.retired_reason):
        owner = await db.scalar(select(User).where(User.account_identity == api_key.owner_identity))
        if owner is not None:
            captures.append(AccountCapture(api_key.owner_identity, None, api_key.user_id or 0))
    proof = await guard_accounts(db, captures, require_active=False)
    await validate_captured(
        db, current_user._auth_capture, required_permissions=(Permission.API_KEYS_DELETE.value,), proof=proof
    )
    api_key = (
        await db.execute(
            select(APIKey)
            .where(APIKey.connector_identity == api_key.connector_identity)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if api_key is None:
        raise HTTPException(404, "API key not found")
    await db.delete(api_key)
    await db.commit()

    return {"message": "API key deleted"}
