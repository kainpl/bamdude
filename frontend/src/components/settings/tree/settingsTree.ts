// The Settings page's navigation tree — the one map of what Settings holds.
//
// Top level: the pages (what used to be the tab strip). Below a page: its
// sections — each one a card on that page, reached by scrolling to its DOM id
// — and, for the three pages that had sub-tabs, its sub-pages, which open a
// page of their own and carry their own sections.
//
// ⚠️ Every `anchor` here is an `id` on the page (a card, or a sub-page's
// wrapper). `settingsTree.test.ts` fails on an anchor nobody renders and on a
// `card-*` id in the settings sources the tree does not name, so the tree and
// the page cannot drift apart silently.
//
// What a search finds inside a section (its settings' names and descriptions)
// is not written here: `settingsSearchIndex.generated.json` is read from the
// sources by `scripts/settings-search-index.mjs`, keyed by the same anchors.

import type { LucideIcon } from 'lucide-react';
import {
  Bell,
  Cylinder,
  Database,
  Key,
  Lightbulb,
  Plug,
  Printer,
  ScanEye,
  Settings,
  Slice,
  Users,
  Video,
  Wifi,
  Wrench,
  Lock,
  Mail,
  Shield,
  Tag,
  FileText, Truck,
} from 'lucide-react';
import { canIssue } from '../../../utils/workshopRights';
import type { Permission } from '../../../api/client';

export const SETTINGS_PAGES = [
  'general',
  'nova-poshta',
  'slicing',
  'printing',
  'maintenance',
  'camera',
  'filament',
  'notifications',
  'plugs',
  'network',
  'wled',
  'virtual-printer',
  'apikeys',
  'failure-detection',
  'users',
  'backup',
] as const;
export type SettingsPageId = (typeof SETTINGS_PAGES)[number];

/** The sub-pages of the pages that have them. A page without `sub` shows its
 *  first (default) sub-page: users → users, filament → general, notifications → providers. */
export type UsersSubPage = 'users' | 'email' | 'ldap' | 'twofa' | 'oidc' | 'printer-access' | 'security';
export type FilamentSubPage = 'general' | 'marking';
export type NotificationsSubPage = 'providers' | 'templates';
export type SettingsSubPage = UsersSubPage | FilamentSubPage | NotificationsSubPage;

export const DEFAULT_SUB_PAGE: Partial<Record<SettingsPageId, SettingsSubPage>> = {
  users: 'users',
  filament: 'general',
  notifications: 'providers',
};

export const SUB_PAGES: Partial<Record<SettingsPageId, readonly SettingsSubPage[]>> = {
  users: ['users', 'email', 'ldap', 'twofa', 'oidc', 'printer-access', 'security'],
  filament: ['general', 'marking'],
  notifications: ['providers', 'templates'],
};

/** Who is looking — the gates a node is hidden by. The page applies the same
 *  gates to what it renders; a section the gate lets through but the page does
 *  not draw (a card that waits for data) is hidden by its absence instead. */
export interface SettingsAccess {
  isAdmin: boolean;
  signedIn?: boolean;
  hasPermission: (permission: Permission) => boolean;
}

export interface SettingsTreeNode {
  /** Unique key: a page id, `page/sub` for a sub-page, the anchor for a section. */
  key: string;
  kind: 'page' | 'section';
  labelKey: string;
  labelFallback?: string;
  /** Extra search words (lowercase, English) — what a person might type that
   *  the label and the settings' own texts do not say. */
  keywords?: string;
  icon?: LucideIcon;
  page: SettingsPageId;
  /** The sub-page this node opens (page nodes) or lives on (sections). */
  sub?: SettingsSubPage;
  /** DOM id to scroll to — a section's card, or a sub-page's wrapper. */
  anchor: string;
  visible?: (access: SettingsAccess) => boolean;
  children?: SettingsTreeNode[];
}

const admin = (a: SettingsAccess) => a.isAdmin;
const adminReader = (a: SettingsAccess) => a.isAdmin && a.hasPermission('settings:read');
const can = (permission: Permission) => (a: SettingsAccess) => a.hasPermission(permission);

function section(
  page: SettingsPageId,
  anchor: string,
  labelKey: string,
  extra: Partial<Omit<SettingsTreeNode, 'key' | 'kind' | 'page' | 'anchor' | 'labelKey'>> = {},
): SettingsTreeNode {
  return { key: anchor, kind: 'section', page, anchor, labelKey, ...extra };
}

function subPage(
  page: SettingsPageId,
  sub: SettingsSubPage,
  labelKey: string,
  extra: Partial<Omit<SettingsTreeNode, 'key' | 'kind' | 'page' | 'anchor' | 'labelKey' | 'sub'>> = {},
): SettingsTreeNode {
  const children = extra.children?.map((child) => ({ ...child, sub }));
  return { key: `${page}/${sub}`, kind: 'page', page, sub, anchor: `page-${page}-${sub}`, labelKey, ...extra, children };
}

export const SETTINGS_TREE: SettingsTreeNode[] = [
  {
    key: 'general',
    kind: 'page',
    page: 'general',
    anchor: 'page-general',
    labelKey: 'settings.tabs.general',
    icon: Settings,
    keywords: 'general',
    children: [
      section('general', 'card-general', 'settings.tree.languageAndFormats', {
        keywords: 'language date time format default view start page locale',
      }),
      section('general', 'card-appearance', 'settings.appearance', {
        keywords: 'theme dark light accent background colour color tab title progress',
      }),
      section('general', 'card-external-links', 'externalLinks.title', {
        keywords: 'sidebar links navigation external custom link',
      }),
      section('general', 'card-sidebar', 'settings.sidebar', { keywords: 'sidebar order navigation menu hide' }),
      section('general', 'card-archive', 'settings.archiveSettings', {
        keywords: 'archive auto save thumbnails timelapse cleanup',
      }),
      section('general', 'card-file-manager', 'settings.fileManager', { keywords: 'file manager disk library scan' }),
      section('general', 'card-updates', 'settings.updates', {
        keywords: 'updates version firmware beta release notes',
      }),
      section('general', 'card-data-management', 'settings.dataManagement', {
        keywords: 'data storage disk usage logs retention clear',
      }),
      section('general', 'card-document-supplier', 'settings.documentSupplier.title', {
        keywords: 'dispatch note supplier requisites iban documents company',
      }),
    ],
  },
  {
    key: 'slicing',
    kind: 'page',
    page: 'slicing',
    anchor: 'page-slicing',
    labelKey: 'settings.tabs.slicing',
    icon: Slice,
    keywords: 'slicing slicer',
    children: [
      section('slicing', 'card-slicer-configuration', 'settings.tree.slicerConfiguration', {
        keywords: 'preferred slicer orcaslicer bambu studio desktop open in slicer slice engine sidecar api url health stall timeout',
      }),
      section('slicing', 'card-slicer-pipelines', 'settings.pipelines.title', {
        keywords: 'saved slice settings pipeline preset printer process filament bed',
      }),
    ],
  },
  {
    key: 'printing',
    kind: 'page',
    page: 'printing',
    anchor: 'page-printing',
    labelKey: 'settings.tabs.printing',
    icon: Printer,
    keywords: 'printing printer',
    children: [
      section('printing', 'card-print-options-prefs', 'printOptionsPrefs.cardTitle', {
        labelFallback: 'Saved Print Profiles',
        keywords: 'print options profile preferences saved per user model toggles bed leveling flow timelapse mesh swap macros copy',
      }),
      section('printing', 'card-printer-locations', 'printers.locations.title', {
        keywords: 'locations places rooms shelves',
        visible: can('printers:update'),
      }),
      section('printing', 'card-printer-tags', 'printers.tags.title', {
        keywords: 'tags labels groups',
        visible: can('printers:update'),
      }),
      section('printing', 'card-archived-printers', 'printers.archive.sectionTitle', {
        keywords: 'archived printers retired restore',
        visible: can('printers:delete'),
      }),
      section('printing', 'card-cost-tracking', 'settings.costTracking', {
        keywords: 'cost currency price kwh electricity energy filament price',
      }),
      section('printing', 'card-macros', 'settings.macros', { keywords: 'macros gcode swap farmloop swapmod autoclear' }),
      section('printing', 'card-gcode-injection', 'settings.gcodeInjection', {
        keywords: 'gcode injection start end snippet',
      }),
      section('printing', 'card-queue', 'settings.queueAndScheduling', {
        keywords: 'queue scheduling staggered batch delay start group load power phase plate clear confirm auto queue printer order any model print hours idle priority eta forecast operator absence',
      }),
      section('printing', 'card-preheat', 'settings.preheatTitle', {
        keywords: 'preheat heat soak chamber temperature',
      }),
    ],
  },
  {
    key: 'maintenance',
    kind: 'page',
    page: 'maintenance',
    anchor: 'page-maintenance',
    labelKey: 'settings.tabs.maintenance',
    icon: Wrench,
    keywords: 'maintenance service upkeep downtime',
    children: [
      section('maintenance', 'card-maintenance-general', 'settings.maintenance.general', {
        keywords: 'reset confirm dialog comment extended maintenance downtime journal spare parts stock',
      }),
      section('maintenance', 'card-maintenance-types', 'maintenance.maintenanceTypes', {
        keywords: 'maintenance types tasks interval hours days prints grams icon wiki models custom defaults restore',
        visible: can('maintenance:read'),
      }),
      section('maintenance', 'card-maintenance-intervals', 'maintenance.intervalOverrides', {
        keywords: 'interval override per printer custom',
        visible: can('maintenance:read'),
      }),
      section('maintenance', 'card-downtime-causes', 'downtime.causes.title', {
        keywords: 'downtime causes reasons categories planned archive models swap mode',
        visible: can('maintenance:read'),
      }),
      section('maintenance', 'card-downtime-hms', 'downtime.hms.title', {
        keywords: 'hms codes exclusions not downtime runout notice',
        visible: can('maintenance:read'),
      }),
    ],
  },
  {
    key: 'camera',
    kind: 'page',
    page: 'camera',
    anchor: 'page-camera',
    labelKey: 'settings.tabs.camera',
    icon: Video,
    keywords: 'camera cameras video',
    children: [
      section('camera', 'card-camera', 'settings.tree.cameraSetup', {
        keywords: 'camera view mode window overlay embedded chamber light external video stream rtsp mjpeg usb snapshot rotation other standalone room',
      }),
      section('camera', 'card-camera-tokens', 'cameraTokens.title', {
        keywords: 'camera token long-lived home assistant frigate kiosk stream cam wall status monitor tv',
      }),
      section('camera', 'card-stream-overlay', 'streamOverlay.builder.title', {
        labelFallback: 'Streaming Overlay',
        keywords: 'streaming overlay obs browser source stream url token logo',
      }),
    ],
  },
  {
    key: 'filament',
    kind: 'page',
    page: 'filament',
    anchor: 'page-filament',
    labelKey: 'settings.tabs.filament',
    icon: Cylinder,
    keywords: 'filament spool spools',
    children: [
      section('filament', 'card-spoolman', 'settings.filamentTracking', {
        keywords: 'spoolman tracking inventory sync remote integration mode',
      }),
      section('filament', 'card-threedfp', 'settings.threedfp.title', {
        keywords: '3d filament profiles 3dfp barcode lookup price reorder connect account',
        visible: can('threedfp:auth'),
      }),
      section('filament', 'card-kotushkin', 'kotushkin.title', {
        keywords: 'kotushkin prices price shop shops ukraine buy cost connect',
      }),
      section('filament', 'card-filament-checks', 'settings.filamentChecks', {
        keywords: 'filament checks warning runout remaining print modal custom mapping',
      }),
      section('filament', 'card-usage-accuracy', 'settings.usageAccuracy.title', {
        keywords: 'usage accuracy weight grams consumption',
      }),
      section('filament', 'card-ams-thresholds', 'settings.amsDisplayThresholds', {
        keywords: 'ams thresholds humidity temperature history retention drying alarm',
      }),
      section('filament', 'card-drying-schedules', 'settings.dryingSchedules.title', {
        keywords: 'drying schedule dryer',
        visible: can('printers:read'),
      }),
      section('filament', 'card-spool-display-name', 'settings.spoolDisplayName.title', {
        keywords: 'spool name template display',
      }),
      section('filament', 'card-spool-sort-order', 'settings.spoolSortOrder.title', { keywords: 'spool sort order' }),
      section('filament', 'card-spool-catalog', 'settings.catalog.spoolCatalog', {
        keywords: 'spool catalog brand material weight import export',
      }),
      section('filament', 'card-color-catalog', 'settings.colorCatalog.title', {
        keywords: 'color colour catalog names hex',
      }),
      subPage('filament', 'marking', 'settings.tabs.filamentMarking', {
        icon: Tag,
        keywords: 'marking labels stickers',
        children: [
          section('filament', 'card-label-designs', 'labelEditor.title', {
            keywords: 'label template design editor sticker niimbot barcode qr code placeholder print printer bridge cassette',
          }),
          section('filament', 'card-label-sheets', 'labelSheets.title', {
            keywords: 'sheet sheets avery paper page grid columns rows margin gap label stickers a4 a5 letter 4x6 thermal',
          }),
          section('filament', 'card-label-devices', 'labelDevices.title', {
            keywords: 'label printer device niimbot bridge',
            visible: can('label_devices:manage'),
          }),
        ],
      }),
    ],
  },
  {
    key: 'notifications',
    kind: 'page',
    page: 'notifications',
    anchor: 'page-notifications',
    labelKey: 'settings.tabs.notifications',
    icon: Bell,
    keywords: 'notifications providers telegram discord email webhook ntfy pushover home assistant digest log',
    children: [
      section('notifications', 'card-notification-providers', 'settings.providers', {
        keywords: 'providers telegram discord email webhook ntfy pushover test log',
      }),
      subPage('notifications', 'templates', 'settings.messageTemplates', {
        icon: FileText,
        keywords: 'message templates notification text edit',
      }),
    ],
  },
  {
    key: 'plugs',
    kind: 'page',
    page: 'plugs',
    anchor: 'page-plugs',
    labelKey: 'settings.tabs.smartPlugs',
    icon: Plug,
    keywords: 'smart plugs sensors zigbee home assistant energy power automation tapo kasa tplink shelly tasmota discovery kwh monitoring',
    children: [
      section('plugs', 'card-zigbee-coordinator', 'settings.zigbee.title', {
        keywords: 'zigbee coordinator dongle pairing',
      }),
      section('plugs', 'card-plug-stall', 'settings.tree.plugStallReminder', {
        keywords: 'stalled plug energy counter warning reminder',
      }),
      section('plugs', 'card-energy-summary', 'settings.energySummary', { keywords: 'energy summary kwh cost total' }),
      section('plugs', 'card-smart-plugs', 'settings.tree.plugList', {
        keywords: 'smart plugs list add tapo kasa shelly tasmota',
      }),
      section('plugs', 'card-sensors', 'settings.zigbee.sensors.title', {
        keywords: 'sensors temperature humidity storage zigbee home assistant',
      }),
    ],
  },
  {
    key: 'network',
    kind: 'page',
    page: 'network',
    anchor: 'page-network',
    labelKey: 'settings.tabs.network',
    icon: Wifi,
    keywords: 'network integration',
    children: [
      section('network', 'card-manyfold', 'manyfold.connectionTitle', { keywords: 'manyfold model source library' }),
      section('network', 'card-external-url', 'settings.externalUrl', {
        keywords: 'external url reverse proxy public notification link',
      }),
      section('network', 'card-ftp-retry', 'settings.ftpRetry', { keywords: 'ftp retry upload retries backoff timeout' }),
      section('network', 'card-home-assistant', 'settings.homeAssistant', {
        keywords: 'home assistant ha hass token url integration',
      }),
      section('network', 'card-mqtt', 'settings.mqttPublishing', { keywords: 'mqtt publishing broker topic' }),
      section('network', 'card-prometheus', 'settings.prometheusMetrics', {
        keywords: 'prometheus metrics grafana monitoring bearer token',
      }),
      section('network', 'card-drukarmy', 'drukarmy.title', {
        keywords: 'drukarmy друкармія volunteer community connect account',
        visible: can('drukarmy:auth'),
      }),
      section('network', 'card-cloud-link', 'settings.tabs.cloudLink', { keywords: 'cloud link portal remote pairing publish' }),
    ],
  },
  {
    key: 'nova-poshta', kind: 'page', page: 'nova-poshta', anchor: 'page-nova-poshta',
    labelKey: 'npOrigin.nav', icon: Truck,
    keywords: 'nova poshta nova post shipping shipper sender delivery key api Нова пошта НП ТТН доставка ключ відправник',
    visible: a => !!a.signedIn && a.hasPermission('orders:read') && canIssue(a.hasPermission),
  },
  {
    key: 'wled',
    kind: 'page',
    page: 'wled',
    anchor: 'page-wled',
    labelKey: 'settings.tabs.wled',
    icon: Lightbulb,
    keywords: 'wled led strip light status colour color',
    visible: can('printers:update'),
  },
  {
    key: 'virtual-printer',
    kind: 'page',
    page: 'virtual-printer',
    anchor: 'page-virtual-printer',
    labelKey: 'settings.tabs.virtualPrinter',
    icon: Printer,
    keywords:
      'virtual printer proxy archive slicer bambustudio orcaslicer ip bind port certificate connect personal access code instructions',
  },
  {
    key: 'apikeys',
    kind: 'page',
    page: 'apikeys',
    anchor: 'page-apikeys',
    labelKey: 'settings.tabs.apiKeys',
    icon: Key,
    keywords: 'api keys token',
    children: [
      section('apikeys', 'card-api-keys', 'settings.tree.apiKeyList', {
        keywords: 'api keys create permission scope token bearer',
      }),
      section('apikeys', 'card-webhooks', 'settings.webhookEndpoints', { keywords: 'webhook endpoint post http' }),
      section('apikeys', 'card-mcp', 'settings.mcp.title', { keywords: 'mcp ai assistant codex claude chatgpt skill plugin' }),
      section('apikeys', 'card-api-browser', 'settings.apiBrowser', {
        keywords: 'api browser documentation test endpoints',
      }),
    ],
  },
  {
    key: 'failure-detection',
    kind: 'page',
    page: 'failure-detection',
    anchor: 'page-failure-detection',
    labelKey: 'settings.tabs.failureDetection',
    labelFallback: 'Failure Detection',
    icon: ScanEye,
    keywords: 'failure detection ai ml obico octoeverywhere spaghetti detect monitoring',
    children: [
      section('failure-detection', 'card-fd-provider', 'failureDetection.provider', {
        keywords: 'provider obico octoeverywhere choose detector',
      }),
      section('failure-detection', 'card-fd-ml', 'failureDetection.title', {
        keywords: 'ml model url token action pause notify sensitivity evidence frames',
      }),
      section('failure-detection', 'card-fd-perprinter', 'failureDetection.perPrinterTitle', {
        keywords: 'per printer enable monitored printers',
      }),
      section('failure-detection', 'card-fd-status', 'failureDetection.statusTitle', {
        keywords: 'status running connection',
      }),
      section('failure-detection', 'card-fd-history', 'failureDetection.historyTitle', {
        keywords: 'history log events signals saved frames',
      }),
    ],
  },
  {
    key: 'users',
    kind: 'page',
    page: 'users',
    anchor: 'page-users',
    labelKey: 'settings.tabs.users',
    icon: Users,
    keywords: 'users accounts authentication login',
    children: [
      section('users', 'card-session-policy', 'settings.sessionPolicy.title', {
        labelFallback: 'Session Policy',
        keywords: 'session timeout expiry logout remember me jwt token lifetime',
      }),
      section('users', 'card-current-user', 'settings.currentUser', { keywords: 'current user profile password change' }),
      section('users', 'card-users', 'settings.users', {
        keywords: 'users accounts list roles administrators operators viewers',
      }),
      section('users', 'card-groups', 'settings.groups', { keywords: 'groups roles permissions' }),
      subPage('users', 'email', 'settings.tabs.emailAuth', {
        icon: Mail,
        keywords: 'smtp email send server port password auth starttls ssl advanced authentication',
        visible: adminReader,
      }),
      subPage('users', 'ldap', 'settings.tabs.ldap', {
        icon: Shield,
        keywords: 'ldap active directory ad authentication bind dn search base group mapping',
        visible: adminReader,
      }),
      subPage('users', 'twofa', 'settings.tabs.twoFa', {
        icon: Lock,
        keywords: '2fa two factor totp authenticator backup codes otp',
        children: [
          section('users', 'card-2fa-totp', 'settings.twoFa.totpTitle', { keywords: 'totp authenticator app qr backup codes' }),
          section('users', 'card-2fa-emailotp', 'settings.twoFa.emailOtpTitle', { keywords: 'email otp code' }),
          section('users', 'card-2fa-linked', 'settings.twoFa.linkedAccounts', { keywords: 'linked sso accounts oidc' }),
        ],
      }),
      subPage('users', 'oidc', 'settings.tabs.oidc', {
        icon: Shield,
        keywords: 'sso oidc openid single sign on provider local login',
        visible: admin,
      }),
      subPage('users', 'printer-access', 'settings.printerAccess.tab', {
        icon: Printer,
        keywords: 'printer access limit group team printers locations who has access restrict',
        visible: admin,
      }),
      subPage('users', 'security', 'settings.tabs.security', {
        icon: Shield,
        keywords: 'security encryption key mfa status fernet',
        visible: admin,
      }),
    ],
  },
  {
    key: 'backup',
    kind: 'page',
    page: 'backup',
    anchor: 'page-backup',
    labelKey: 'settings.tabs.backup',
    icon: Database,
    keywords: 'backup restore',
    visible: admin,
    children: [
      section('backup', 'card-git-backup', 'backup.gitBackup', { keywords: 'github gitlab git cloud sync profiles archives' }),
      section('backup', 'card-backup-history', 'backup.history', { keywords: 'history log runs' }),
      section('backup', 'card-local-backup', 'backup.localBackup', { keywords: 'download restore zip local' }),
      section('backup', 'card-scheduled-backup', 'backup.scheduledLocalBackup.title', { keywords: 'schedule automatic' }),
    ],
  },
];

/** Every node, depth first, with its ancestors. */
export function walkTree(
  nodes: SettingsTreeNode[] = SETTINGS_TREE,
  visit: (node: SettingsTreeNode, ancestors: SettingsTreeNode[]) => void,
  ancestors: SettingsTreeNode[] = [],
): void {
  for (const node of nodes) {
    visit(node, ancestors);
    if (node.children) walkTree(node.children, visit, [...ancestors, node]);
  }
}

/** The tree as this reader may see it — gated nodes removed. */
export function visibleTree(access: SettingsAccess, nodes: SettingsTreeNode[] = SETTINGS_TREE): SettingsTreeNode[] {
  return nodes
    .filter((node) => !node.visible || node.visible(access))
    .map((node) => (node.children ? { ...node, children: visibleTree(access, node.children) } : node));
}

/** The node an anchor names (a section or a sub-page wrapper), if any. */
export function nodeByAnchor(anchor: string): SettingsTreeNode | undefined {
  let found: SettingsTreeNode | undefined;
  walkTree(SETTINGS_TREE, (node) => {
    if (!found && node.anchor === anchor) found = node;
  });
  return found;
}

/** The DOM id of one channel's card on the Notifications page. */
export const providerCardAnchor = (id: number) => `notification-provider-${id}`;

/** The DOM id of the page (or sub-page) a location shows. */
export function locationAnchor({ page, sub }: { page: SettingsPageId; sub?: SettingsSubPage }): string {
  return sub && sub !== DEFAULT_SUB_PAGE[page] ? `page-${page}-${sub}` : `page-${page}`;
}

export function isSettingsPage(value: string | null | undefined): value is SettingsPageId {
  return !!value && (SETTINGS_PAGES as readonly string[]).includes(value);
}

export function isSubPageOf(page: SettingsPageId, value: string | null | undefined): value is SettingsSubPage {
  return !!value && !!SUB_PAGES[page]?.includes(value as SettingsSubPage);
}
