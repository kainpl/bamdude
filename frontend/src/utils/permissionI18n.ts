// eslint-disable-next-line @typescript-eslint/no-explicit-any
type TFn = (...args: any[]) => any;

/**
 * Get localized permission category name.
 * Categories are English strings from backend (e.g. "Printers", "Smart Plugs").
 */
export function getPermissionCategoryName(dbName: string, t: TFn): string {
  const key = CATEGORY_KEYS[dbName];
  return key ? t(`permissions.categories.${key}`, dbName) : dbName;
}

/**
 * Get localized permission label.
 * Labels come from backend as "{Action} {Resource}" (e.g. "Read Printers", "Control Smart Plugs").
 * We split and translate action + resource separately for natural word order per language.
 */
export function getPermissionLabel(dbLabel: string, t: TFn): string {
  // Try direct mapping first (for irregular labels)
  const directKey = LABEL_OVERRIDES[dbLabel];
  if (directKey) return t(`permissions.labels.${directKey}`, dbLabel);

  // Split "Action Resource" pattern
  const firstSpace = dbLabel.indexOf(' ');
  if (firstSpace === -1) return dbLabel;

  const action = dbLabel.substring(0, firstSpace);
  const resource = dbLabel.substring(firstSpace + 1);

  const actionKey = ACTION_KEYS[action];
  const resourceKey = CATEGORY_KEYS[resource];

  if (actionKey && resourceKey) {
    return t('permissions.labelTemplate', {
      action: t(`permissions.actions.${actionKey}`, action),
      resource: t(`permissions.categories.${resourceKey}`, resource),
      defaultValue: dbLabel,
    });
  }

  return dbLabel;
}

const CATEGORY_KEYS: Record<string, string> = {
  // Section-header forms (PERMISSION_CATEGORIES keys in `core/permissions.py`).
  'Printers': 'printers',
  'Archives': 'archives',
  'Queue': 'queue',
  'Library': 'library',
  'MakerWorld': 'makerworld',
  'Manyfold': 'manyfold',
  'Orders': 'orders',
  'Products': 'products',
  'Customers': 'customers',
  'Stock': 'stock',
  'Filaments': 'filaments',
  'Inventory': 'inventory',
  'Smart Plugs': 'smartPlugs',
  'Camera': 'camera',
  'Maintenance': 'maintenance',
  'Spare Parts': 'spareParts',
  'K-Profiles': 'kProfiles',
  'Notifications': 'notifications',
  'External Links': 'externalLinks',
  'Discovery': 'discovery',
  'Firmware': 'firmware',
  'Stats & History': 'statsHistory',
  'System': 'system',
  'Farm': 'system',
  'Settings': 'settings',
  'Backup': 'backup',
  'Cloud': 'cloud',
  'Cloud Link': 'cloudLink',
  'API Keys': 'apiKeys',
  'User Management': 'userManagement',
  'Notification Templates': 'notificationTemplates',
  'WebSocket': 'websocket',

  // Per-permission resource forms — backend `_permission_label` runs
  // `resource.replace("_", " ").title()` on the snake_case half of
  // `permission.value`. Python's `str.title()` only capitalises the first
  // letter of each word, so "api_keys" → "Api Keys" (lowercase 'pi'),
  // "kprofiles" → "Kprofiles" (lowercase 'p'), "makerworld" → "Makerworld",
  // "websocket" → "Websocket". These aliases route those forms to the
  // existing locale keys above so individual permission labels render
  // localised next to their (already-localised) section headers.
  'Api Keys': 'apiKeys',
  'Kprofiles': 'kProfiles',
  'Makerworld': 'makerworld',
  'Websocket': 'websocket',

  // Resources that don't have their own section header (the section bucket
  // groups multiple resources together — e.g. "User Management" buckets
  // both `users:*` and `groups:*`; "Stats & History" buckets `stats:*` and
  // `ams_history:*`; "Backup" buckets `git:*`). The per-permission label
  // surfaces the underlying resource, which needs its own locale entry.
  'Users': 'users',
  'Groups': 'groups',
  'Git': 'git',
  'Stats': 'stats',
  'Ams History': 'amsHistory',
};

const ACTION_KEYS: Record<string, string> = {
  'Read': 'read',
  'Create': 'create',
  'Update': 'update',
  'Delete': 'delete',
  'Control': 'control',
  'Upload': 'upload',
  'Reprint': 'reprint',
  'Reorder': 'reorder',
  'View': 'view',
  'Scan': 'scan',
  'Backup': 'backup',
  'Restore': 'restore',
  'Auth': 'auth',
  'Purge': 'purge',
  'Import': 'import',
  'Connect': 'connect',
  'Manage': 'manage',
  'Move': 'move',
  'Adjust': 'adjust',
};

// Labels that don't follow the simple "Action Resource" pattern
const LABEL_OVERRIDES: Record<string, string> = {
  'Resume Farm': 'farmResume',
  'Files Printers': 'printerFiles',
  'Ams Rfid Printers': 'amsRfid',
  'Clear Plate Printers': 'clearPlate',
  'Options Printers': 'printerOptions',
  // threedfp:auth – the backend names it itself (groups.py _LABEL_OVERRIDES).
  'Connect 3D Filament Profiles': 'threedfpAuth',
  'Connect DrukArmy': 'drukarmyAuth',
  'Update Own Archives': 'updateOwnArchives',
  'Update All Archives': 'updateAllArchives',
  'Delete Own Archives': 'deleteOwnArchives',
  'Delete All Archives': 'deleteAllArchives',
  'Reprint Own Archives': 'reprintOwnArchives',
  'Reprint All Archives': 'reprintAllArchives',
  'Update Own Queue': 'updateOwnQueue',
  'Update All Queue': 'updateAllQueue',
  'Delete Own Queue': 'deleteOwnQueue',
  'Delete All Queue': 'deleteAllQueue',
  'Update Own Library': 'updateOwnLibrary',
  'Update All Library': 'updateAllLibrary',
  'Delete Own Library': 'deleteOwnLibrary',
  'Delete All Library': 'deleteAllLibrary',
  // library:notes_write → "Notes Write Library" (multi-word action)
  'Notes Write Library': 'libraryNotesWrite',
  'View Assignments Inventory': 'viewAssignments',
  'User Email Notifications': 'userEmailNotifications',
  // stats:filter_by_user → "Filter By User Stats" (multi-word action)
  'Filter By User Stats': 'statsFilterByUser',
  // orders:file_prints → "File Prints Orders" (multi-word action)
  'File Prints Orders': 'filePrintsOrders',
};
