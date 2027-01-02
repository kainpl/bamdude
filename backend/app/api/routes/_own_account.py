"""What a person is told of their own account: by the sign-in, with a second factor or without, and by ``/auth/me``."""

from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import user_restricted
from backend.app.core.remote_arrival import arrived_remote
from backend.app.models.user import User
from backend.app.schemas.auth import GroupBrief, RemoteView, UserResponse
from backend.app.services.remote_access import rules


def _remote_view(user: User) -> RemoteView | None:
    """Opened from afar: what the page may offer and until when. At home nothing."""
    if not arrived_remote():
        return None
    return RemoteView(
        groups=dict(rules.current.in_force().states),
        until=rules.current.term and rules.current.term.until,
        seconds_left=rules.current.seconds_left(),
        may_close=user.holds(Permission.CLOUD_LINK_MANAGE),
    )


def own_account(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        is_admin=user.is_admin,
        # The way this session was made, when it is known: an account may have more than one.
        auth_source=getattr(user, "_auth_source", None) or getattr(user, "auth_source", None) or "local",
        groups=[GroupBrief(id=group.id, name=group.name) for group in user.groups],
        permissions=sorted(user.get_permissions()),
        printers_restricted=user_restricted(user),
        created_at=user.created_at.isoformat(),
        remote=_remote_view(user),
    )
