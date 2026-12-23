"""Group management API routes."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.admin_membership import LAST_ADMIN_DEMOTION, require_other_active_admin
from backend.app.core.auth import RequireAdmin, RequirePermission
from backend.app.core.auth_lifetime import capture_account, guard_accounts, validate_captured
from backend.app.core.database import get_db
from backend.app.core.permissions import (
    ALL_PERMISSIONS,
    PERMISSION_CATEGORIES,
    Permission,
)
from backend.app.models.group import Group
from backend.app.models.user import ADMIN_GROUP_NAME, User
from backend.app.schemas.group import (
    GroupCreate,
    GroupDetailResponse,
    GroupResponse,
    GroupUpdate,
    PermissionCategory,
    PermissionInfo,
    PermissionsListResponse,
    UserBrief,
)

router = APIRouter(prefix="/groups", tags=["groups"])


# Labels the "Action Resource" pattern would make meaningless ("Auth Threedfp").
_LABEL_OVERRIDES = {
    Permission.THREEDFP_AUTH: "Connect 3D Filament Profiles",
    Permission.DRUKARMY_AUTH: "Connect PrintArmy",
}


def _permission_label(perm: Permission) -> str:
    """Convert permission enum to human-readable label."""
    if perm in _LABEL_OVERRIDES:
        return _LABEL_OVERRIDES[perm]
    # e.g., "printers:read" -> "Read Printers"
    parts = perm.value.split(":")
    if len(parts) == 2:
        resource, action = parts
        resource = resource.replace("_", " ").title()
        action = action.replace("_", " ").title()
        return f"{action} {resource}"
    return perm.value


@router.get("/permissions", response_model=PermissionsListResponse)
async def list_permissions(
    _: User | None = RequirePermission(Permission.GROUPS_READ),
):
    """List all available permissions organized by category."""
    categories = []
    for name, perms in PERMISSION_CATEGORIES.items():
        categories.append(
            PermissionCategory(
                name=name,
                permissions=[PermissionInfo(value=p.value, label=_permission_label(p)) for p in perms],
            )
        )
    return PermissionsListResponse(
        categories=categories,
        all_permissions=ALL_PERMISSIONS,
    )


async def _apply_printer_access(
    db: AsyncSession,
    group: Group,
    restrict_printers: bool | None,
    printer_ids: list[int] | None,
    location_ids: list[int] | None,
) -> None:
    """Write the group's printer access (N62 spec §6): its flag, its printers, its locations.

    Every check before the first write. Administrators is never restricted — its members are
    administrators and reach every printer anyway. Writes go through ``core/printer_scope``.
    """
    from backend.app.core.printer_scope import set_group_access

    if restrict_printers and group.name == ADMIN_GROUP_NAME:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="The Administrators group cannot be limited to printers"
        )
    await set_group_access(db, group, restrict=restrict_printers, printer_ids=printer_ids, location_ids=location_ids)


def _apply_filament_access(group: Group, data: GroupCreate | GroupUpdate) -> None:
    """Write the group's filament access (N52 spec §6.6): its flag, its mode, its rules.

    Administrators is never restricted — its members are administrators and may use every
    filament anyway. Writes go through ``core/filament_scope``, which normalises the rules.
    """
    from backend.app.core.filament_scope import set_group_filament_access

    if data.restrict_filaments and group.name == ADMIN_GROUP_NAME:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="The Administrators group cannot be limited to filaments"
        )
    set_group_filament_access(
        group, restrict=data.restrict_filaments, mode=data.filament_rule_mode, rules=data.filament_rules
    )


async def _response(db: AsyncSession, group: Group, user_count: int) -> GroupResponse:
    from backend.app.core.filament_scope import group_filament_access
    from backend.app.core.printer_scope import group_access

    printer_ids, location_ids = await group_access(db, group.id)
    return GroupResponse(
        id=group.id,
        name=group.name,
        description=group.description,
        permissions=group.permissions or [],
        is_system=group.is_system,
        user_count=user_count,
        restrict_printers=bool(group.restrict_printers),
        printer_ids=printer_ids,
        location_ids=location_ids,
        **group_filament_access(group),
        created_at=group.created_at,
        updated_at=group.updated_at,
    )


@router.get("", response_model=list[GroupResponse])
@router.get("/", response_model=list[GroupResponse])
async def list_groups(
    _: User | None = RequirePermission(Permission.GROUPS_READ),
    db: AsyncSession = Depends(get_db),
):
    """List all groups."""
    result = await db.execute(select(Group).options(selectinload(Group.users)).order_by(Group.name))
    groups = result.scalars().all()
    return [await _response(db, group, len(group.users)) for group in groups]


@router.post("", response_model=GroupResponse, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=GroupResponse, status_code=status.HTTP_201_CREATED)
async def create_group(
    group_data: GroupCreate,
    _admin: User = RequireAdmin(),
    _: User | None = RequirePermission(Permission.GROUPS_CREATE),
    db: AsyncSession = Depends(get_db),
):
    """Create a new group. Admin-only (privilege-escalation hardening)."""
    # Check if group name already exists
    existing = await db.execute(select(Group).where(Group.name == group_data.name))
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Group name already exists",
        )

    # Validate permissions
    invalid_perms = [p for p in group_data.permissions if p not in ALL_PERMISSIONS]
    if invalid_perms:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid permissions: {', '.join(invalid_perms)}",
        )

    group = Group(
        name=group_data.name,
        description=group_data.description,
        permissions=group_data.permissions,
        is_system=False,  # User-created groups are not system groups
        restrict_printers=False,
        restrict_filaments=False,
    )
    _apply_filament_access(group, group_data)
    db.add(group)
    await db.flush()
    await _apply_printer_access(
        db, group, group_data.restrict_printers, group_data.printer_ids, group_data.location_ids
    )
    await db.commit()
    await db.refresh(group)

    return await _response(db, group, 0)


@router.get("/{group_id}", response_model=GroupDetailResponse)
async def get_group(
    group_id: int,
    _: User | None = RequirePermission(Permission.GROUPS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Get a group by ID with user list."""
    result = await db.execute(select(Group).where(Group.id == group_id).options(selectinload(Group.users)))
    group = result.scalar_one_or_none()
    if not group:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    return GroupDetailResponse(
        **(await _response(db, group, len(group.users))).model_dump(),
        users=[UserBrief(id=u.id, username=u.username, is_active=u.is_active) for u in group.users],
    )


@router.patch("/{group_id}", response_model=GroupResponse)
async def update_group(
    group_id: int,
    group_data: GroupUpdate,
    _admin: User = RequireAdmin(),
    _: User | None = RequirePermission(Permission.GROUPS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Update a group. Admin-only (privilege-escalation hardening)."""
    result = await db.execute(select(Group).where(Group.id == group_id).options(selectinload(Group.users)))
    group = result.scalar_one_or_none()
    if not group:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    # Check if updating name to one that already exists
    if group_data.name is not None and group_data.name != group.name:
        existing = await db.execute(select(Group).where(Group.name == group_data.name, Group.id != group_id))
        if existing.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Group name already exists",
            )
        # System groups cannot have their name changed
        if group.is_system:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot rename system groups",
            )
        group.name = group_data.name

    if group_data.description is not None:
        group.description = group_data.description

    if group_data.permissions is not None:
        # System groups (Administrators in particular) carry fixed permission
        # sets the app depends on — stripping them is a denial-of-service
        # vector that even admin callers shouldn't be able to trigger by
        # accident through the generic edit form. Mirrors the rename guard
        # above (upstream Bambuddy security-hardening #1).
        if group.is_system:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot modify permissions of system groups",
            )
        # Validate permissions
        invalid_perms = [p for p in group_data.permissions if p not in ALL_PERMISSIONS]
        if invalid_perms:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid permissions: {', '.join(invalid_perms)}",
            )
        group.permissions = group_data.permissions

    _apply_filament_access(group, group_data)
    await _apply_printer_access(
        db, group, group_data.restrict_printers, group_data.printer_ids, group_data.location_ids
    )

    await db.commit()
    await db.refresh(group)

    return await _response(db, group, len(group.users))


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_group(
    group_id: int,
    _admin: User = RequireAdmin(),
    _: User | None = RequirePermission(Permission.GROUPS_DELETE),
    db: AsyncSession = Depends(get_db),
):
    """Delete a group (non-system groups only). Admin-only."""
    # N07 §C.5: the OIDC policy lock comes before the group row, so a deletion and an
    # issued session that inserts a membership in it (or a provider writer checking
    # its mapping) take the same rows in one order. The FK SET NULL on a provider's
    # default group leaves its revision alone — a deliberate exception (spec §C.1).
    from backend.app.services.oidc_group_sync import lock_oidc_policy

    await lock_oidc_policy(db)
    result = await db.execute(select(Group).where(Group.id == group_id))
    group = result.scalar_one_or_none()
    if not group:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Group not found",
        )

    if group.is_system:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete system groups",
        )

    # SQLite keeps foreign keys off: the group's printer access goes with it explicitly (N62).
    from backend.app.core.printer_scope import forget_group_access

    await forget_group_access(db, group.id)
    await db.delete(group)
    await db.commit()


async def _guard_group_membership(db: AsyncSession, group_id: int, user_id: int, admin: User) -> tuple[Group, User]:
    group = await db.get(Group, group_id)
    if group is None:
        raise HTTPException(404, "Group not found")
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")

    proof = await guard_accounts(db, [admin._auth_capture, capture_account(user)], require_active=False)
    actor = await validate_captured(
        db, admin._auth_capture, required_permissions=(Permission.GROUPS_UPDATE.value,), proof=proof
    )
    if not actor.user.is_admin:
        raise HTTPException(403, "Administrator required")
    return group, user


@router.post("/{group_id}/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def add_user_to_group(
    group_id: int,
    user_id: int,
    _admin: User = RequireAdmin(),
    _: User | None = RequirePermission(Permission.GROUPS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Add a user to a group. Admin-only."""
    group, user = await _guard_group_membership(db, group_id, user_id, _admin)
    if group in user.groups:
        raise HTTPException(400, "User is already in this group")

    user.groups.append(group)
    await db.commit()


@router.delete("/{group_id}/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_user_from_group(
    group_id: int,
    user_id: int,
    _admin: User = RequireAdmin(),
    _: User | None = RequirePermission(Permission.GROUPS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Remove a user from a group. Admin-only."""
    group, user = await _guard_group_membership(db, group_id, user_id, _admin)
    if group not in user.groups:
        raise HTTPException(400, "User is not in this group")

    if group.name == ADMIN_GROUP_NAME:
        if user.is_active:
            await require_other_active_admin(db, user.id, LAST_ADMIN_DEMOTION)
        user.role = "user"

    user.groups.remove(group)
    await db.commit()
