from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, BigInteger, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base
from backend.app.core.permissions import ALL_PERMISSIONS
from backend.app.core.remote_arrival import limits_here

if TYPE_CHECKING:
    from backend.app.models.group import Group
    from backend.app.models.user_email_pref import UserEmailPreference


ADMIN_GROUP_NAME = "Administrators"

# ``User.remote_limits`` of a record no credential was checked for.
AS_THE_REQUEST = object()


class User(Base):
    """User model for authentication and authorization.

    Users can belong to multiple groups, and their permissions are additive
    across all groups. The legacy 'role' field is kept for backward compatibility
    but is_admin property now also considers group membership.
    """

    __tablename__ = "users"

    np_origins: Mapped[list | None] = mapped_column(JSON)
    np_secret: Mapped[str | None] = mapped_column(String(1024), deferred=True)
    shipping_boxes: Mapped[list | None] = mapped_column(JSON)

    id: Mapped[int] = mapped_column(primary_key=True)
    account_identity: Mapped[str] = mapped_column(
        String(36), unique=True, index=True, nullable=False, default=lambda: str(uuid.uuid4())
    )
    session_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    bambu_cloud_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    orca_cloud_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    threedfp_cloud_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    drukarmy_cloud_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    username: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    email: Mapped[str | None] = mapped_column(String(255), unique=True, index=True, nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(
        String(20), default="user"
    )  # "admin" or "user" (legacy, kept for backward compat)
    auth_source: Mapped[str] = mapped_column(String(20), default="local")  # "local", "ldap", or "oidc"
    is_active: Mapped[bool] = mapped_column(default=True)
    # In-app inbox subscription (m176). NULL = defaults (every warning/error event),
    # [] = nothing, [...] = exactly these. Same rule as TelegramChat.notify_events.
    inbox_events: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=None)
    # Personal access code for the virtual printers (m299, upstream #1430): typed into the person's
    # slicer instead of a virtual printer's own code, it is the same sign-in for the slicer and names
    # whose upload it is (``services/virtual_printer/user_codes.py``). Kept readable, as printers' and
    # virtual printers' codes are: the person reads it back to type it in, and the camera bridge
    # matches it before signing in with the printer's own code. NULL until they first open it. A
    # credential: never logged, never answered to anyone but its owner.
    slicer_access_code: Mapped[str | None] = mapped_column(String(8), nullable=True, unique=True, index=True)
    # I2: Last password change timestamp. JWTs issued before this time are rejected
    # as stale (iat < password_changed_at), so a password reset invalidates all
    # existing sessions for that user. NULL on fresh installs / pre-m012 rows.
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    # Per-user Bambu Cloud credentials (when auth is enabled, each user has their own)
    cloud_token: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    # Bambu's refreshToken from the same login response (m152, spec A §3
    # hardening) — lets the server renew the pair on the genuine expiry 401
    # instead of forcing a re-login. NULL for token-auth sign-ins (no refresh
    # token exists for a hand-pasted access token).
    cloud_refresh_token: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    cloud_email: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    cloud_region: Mapped[str | None] = mapped_column(String(10), nullable=True, default=None)
    # Stamped the first time Bambu answers its genuine expiry 401 to a call made
    # with this user's stored token (and, since m152, only after a refresh
    # attempt failed); cleared on a fresh login/logout. Bambu's access token is
    # opaque (no readable expiry), so without this flag a dead credential is
    # indistinguishable from a live one and every cloud surface keeps claiming
    # "connected" (upstream #2562). Migration m109.
    cloud_token_invalid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    # Per-user Orca Cloud credentials. Unlike Bambu Cloud, Orca uses Supabase PKCE
    # with short-lived access tokens (1h) and rotating single-use refresh tokens,
    # so we store the refresh token + expiry alongside the access token.
    orca_cloud_token: Mapped[str | None] = mapped_column(String(2000), nullable=True, default=None)
    orca_cloud_refresh_token: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    orca_cloud_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    orca_cloud_email: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    orca_cloud_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    # Granted scope from the last token response — the UI gates push controls on it (m154).
    orca_cloud_scope: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    # Transient PKCE state held between /orca-cloud/auth/start and /orca-cloud/auth/finish.
    # Cleared on successful finish; expires after 10 minutes if the user abandons the flow.
    orca_cloud_pending_verifier: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    orca_cloud_pending_state: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    orca_cloud_pending_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    # Per-user 3D Filament Profiles connection (upstream #2981, m304). The device flow issues one
    # token with no expiry and no refresh token: the token, the base it was issued by (it is never
    # sent to another), the account's email for the settings card, and the device-code attempt held
    # between /threedfp/device/start and /threedfp/device/poll with the base that issued it. Written
    # only through ``services/cloud_credentials`` (provider ``threedfp``).
    threedfp_token: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    threedfp_token_base: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    threedfp_email: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    threedfp_pending_device_code: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    threedfp_pending_interval: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    threedfp_pending_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    threedfp_pending_base: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)

    # Per-user DrukArmy connection (m321). A 15-minute access token and a one-use refresh token; the
    # connection itself lasts 90 days from ``drukarmy_connected_at``. Connected = a refresh token is
    # stored; ``connected_at`` without one = the connection ended and the card says whose it was. The
    # pairing in flight is stored with what the person needs to approve it, so the card shows it after
    # a reload. Written only by ``services/drukarmy_connection`` (credential provider ``drukarmy``).
    drukarmy_token: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    drukarmy_refresh_token: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    drukarmy_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    drukarmy_connected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    drukarmy_nickname: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    drukarmy_code: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    drukarmy_pending_device_code: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    drukarmy_pending_user_code: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    drukarmy_pending_uri: Mapped[str | None] = mapped_column(String(500), nullable=True, default=None)
    drukarmy_pending_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)

    # Relationship to groups through association table
    groups: Mapped[list[Group]] = relationship(
        "Group",
        secondary="user_groups",
        back_populates="users",
        lazy="selectin",
    )

    # Relationship to email notification preferences
    email_preferences: Mapped[UserEmailPreference | None] = relationship(
        "UserEmailPreference",
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        lazy="select",
    )

    # What is left of this person's rights from afar; None – all of them. Set by the check of the credential this
    # record was read for. A record read without one answers as the request it was read in. (No annotation: the
    # mapping would take it for a column.)
    remote_limits = AS_THE_REQUEST

    def _limits(self):
        return limits_here() if self.remote_limits is AS_THE_REQUEST else self.remote_limits

    @property
    def is_from_afar(self) -> bool:
        return self._limits() is not None

    @property
    def is_administrator(self) -> bool:
        """Is the account an administrator's: the legacy role, or the Administrators group. The same on either side:
        who is told, whose printers and filaments are not cut, whom the last-administrator rule counts."""
        if self.role == "admin":
            return True
        return any(g.name == ADMIN_GROUP_NAME for g in self.groups)

    @property
    def is_admin(self) -> bool:
        """May this person do everything here. Nobody may from afar: an administrator has every right the list of
        groups leaves, and what asks for an administrator refuses."""
        return self.is_administrator and not self.is_from_afar

    def granted_permissions(self) -> set[str]:
        """The rights of the groups the person belongs to, whichever side they came from."""
        permissions: set[str] = set()
        for group in self.groups:
            if group.permissions:
                permissions.update(group.permissions)
        return permissions

    def holds(self, permission: str) -> bool:
        """Does the account itself have the right, whatever is left of it from afar."""
        return self.is_administrator or permission in self.granted_permissions()

    def get_permissions(self) -> set[str]:
        """The rights of the person's groups; from afar, what the list leaves of them (of all, for an administrator)."""
        limits = self._limits()
        if limits is None:
            return self.granted_permissions()
        mine = ALL_PERMISSIONS if self.is_administrator else self.granted_permissions()
        return {permission for permission in mine if limits.allows(permission)}

    def has_permission(self, permission: str) -> bool:
        """Check if user has a specific permission.

        Admins have all permissions. For other users, checks if the permission
        exists in any of their groups. From afar the list has to leave it as well.
        """
        limits = self._limits()
        if limits is not None and not limits.allows(permission):
            return False
        return self.holds(permission)

    def has_all_permissions(self, *permissions: str) -> bool:
        """Check if user has ALL specified permissions.

        Admins have all permissions. For other users, checks if all permissions
        exist in their combined group permissions.
        """
        if self.is_admin:
            return True
        user_permissions = self.get_permissions()
        return all(p in user_permissions for p in permissions)

    def has_any_permission(self, *permissions: str) -> bool:
        """Check if user has ANY of the specified permissions.

        Admins have all permissions. For other users, checks if at least one
        permission exists in their combined group permissions.
        """
        if self.is_admin:
            return True
        user_permissions = self.get_permissions()
        return any(p in user_permissions for p in permissions)

    def wants_inbox_event(self, event_type: str) -> bool:
        """Should this user get an inbox row for ``event_type``? Inactive users never do."""
        from backend.app.services.notification_events import wants_inbox_event

        return bool(self.is_active) and wants_inbox_event(self.inbox_events, event_type)

    def __repr__(self) -> str:
        return f"<User {self.username}>"
