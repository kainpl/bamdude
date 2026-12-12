"""The interface's admin-only rights are exactly the ones every route also asks admin status for.

Some writes take ``RequireAdmin()`` on top of their permission (users and groups, so that no
one makes themselves admin; restoring a backup). A group may still hold such a permission, but
for a non-admin it does nothing. ``ADMIN_ONLY_PERMISSIONS`` (``utils/adminOnlyPermissions.ts``) tells the
interface so: ``hasPermission`` answers false for a non-admin and the group editor marks them.

The list is derived here from the routes themselves, so it cannot drift either way: a right
that some route grants without admin status (``users:update`` also manages other users' saved
print options) must not be hidden, and a newly admin-only one must be marked.
"""

import re
from pathlib import Path

from fastapi.routing import APIRoute

from backend.app.core.permissions import Permission
from backend.app.main import app

SOURCE = Path(__file__).resolve().parents[3] / "frontend" / "src" / "utils" / "adminOnlyPermissions.ts"
PERMISSION_VALUES = {p.value for p in Permission}


def _ui_admin_only() -> set[str]:
    source = SOURCE.read_text(encoding="utf-8")
    match = re.search(r"export const ADMIN_ONLY_PERMISSIONS[^=]*=\s*new Set<Permission>\(\[(.*?)\]\)", source, re.S)
    assert match, "ADMIN_ONLY_PERMISSIONS not found in utils/adminOnlyPermissions.ts"
    return set(re.findall(r"'([a-z_]+:[a-z_]+)'", match.group(1)))


def _permissions_of(call) -> set[str]:
    found: set[str] = set()
    for cell in getattr(call, "__closure__", None) or ():
        try:
            value = cell.cell_contents
        except ValueError:
            continue
        items = value if isinstance(value, (list, tuple, set, frozenset)) else (value,)
        for item in items:
            text = item.value if isinstance(item, Permission) else item
            if isinstance(text, str) and text in PERMISSION_VALUES:
                found.add(text)
    return found


def _walk(dependant):
    for sub in dependant.dependencies:
        if sub.call is not None:
            yield sub.call
        yield from _walk(sub)


def _derived_admin_only() -> set[str]:
    routes_with: dict[str, int] = {}
    admin_routes_with: dict[str, int] = {}
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        calls = list(_walk(route.dependant))
        is_admin = any(getattr(call, "__qualname__", "").startswith("require_admin.") for call in calls)
        permissions = set().union(*(_permissions_of(call) for call in calls)) if calls else set()
        for permission in permissions:
            routes_with[permission] = routes_with.get(permission, 0) + 1
            if is_admin:
                admin_routes_with[permission] = admin_routes_with.get(permission, 0) + 1
    return {p for p, count in routes_with.items() if admin_routes_with.get(p, 0) == count}


def test_the_interface_marks_exactly_the_rights_every_route_reserves_for_admins():
    derived = _derived_admin_only()
    ui = _ui_admin_only()
    assert sorted(ui - derived) == [], "marked admin-only, but some route grants it without admin status"
    assert sorted(derived - ui) == [], "every route asks admin status, but the interface still offers it"


def test_users_update_stays_delegable():
    # PATCH /users/{id} is admin-only, the saved print options of other users are not.
    assert "users:update" not in _derived_admin_only()
