import type { Permission } from '../api/client';

// Rights the backend honours only for admins: every route that asks one of them
// also asks admin status (users and groups, so that no one can make themselves
// admin; restoring a backup). A group may hold them, but for a non-admin they do
// nothing, so hasPermission answers false and the group editor marks them.
// test_admin_only_permissions_match_the_ui.py derives this list from the routes.
export const ADMIN_ONLY_PERMISSIONS: ReadonlySet<Permission> = new Set<Permission>([
  'users:create', 'users:delete',
  'groups:create', 'groups:update', 'groups:delete',
  'settings:restore', 'git:restore',
]);
