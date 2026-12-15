import { useQueueStatus, useMaintenanceAttention } from '../hooks/useQueueStatus';
import { FarmStartupBanner } from './FarmStartupBanner';
import { useState, useEffect, useLayoutEffect, useCallback, useRef, useMemo, Fragment } from 'react';
import { NavLink, Outlet, useNavigate, useLocation } from 'react-router';
import { Globe, Printer, Archive, Calendar, BarChart3, Cloud, Settings, Sun, Moon, Monitor, ChevronLeft, ChevronRight, Keyboard, GripVertical, ArrowUpCircle, Wrench, FolderKanban, FolderOpen, X, Menu, Info, Plug, Bug, LogOut, Key, Loader2, Disc3, ShieldAlert, Bell, BookOpen, Cpu, Thermometer, type LucideIcon } from 'lucide-react';
import { GitHubIcon, TelegramIcon } from './BrandIcons';
import { useTranslation } from 'react-i18next';
import { useHoverIntent } from '../hooks/useHoverIntent';
import { useTheme } from '../contexts/ThemeContext';
import { KeyboardShortcutsModal } from './KeyboardShortcutsModal';
import { InstallAppButton } from './InstallAppButton';
import { useInstallPrompt } from '../hooks/useInstallPrompt';
import { SwitchbarPopover } from './SwitchbarPopover';
import { LanguageMenu } from './LanguageMenu';
import { AccountMenu } from './AccountMenu';
import { SensorsPopover } from './zigbee/SensorsPopover';
import { iconRows } from '../utils/iconRows';
import { useQuery, useQueries } from '@tanstack/react-query';
import { api, supportApi, type Permission } from '../api/client';
import { getIconByName } from './IconPicker';
import { useIsSidebarCompact } from '../hooks/useIsSidebarCompact';
import { useAutoQueuePendingSummary, useQueueSummary } from '../hooks/useQueueItems';
import { useColorCatalogVersion } from '../hooks/useColorCatalogVersion';
import { useUnknownTagPrompt } from '../hooks/useUnknownTagPrompt';
import { useInboxUnreadCount } from '../hooks/useInboxUnreadCount';
import { useWorkshopBadges } from '../hooks/useWorkshopBadges';
import { useDowntimeSummary } from '../hooks/useDowntimeSummary';
import { useSparePartsSummary } from '../hooks/useSparePartsSummary';
import { NavParentItem } from './sidebar/NavParentItem';
import { levelTone, type NavBadges, type NavChild, type NavCountMark } from './sidebar/navChildren';
import { UnknownSpoolModal } from './UnknownSpoolModal';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { CardContent } from './Card';
import { PasswordField } from './PasswordField';
import { checkPasswordComplexity, isPasswordValid } from '../utils/password';
import { parseUTCDate } from '../utils/date';
import { Button } from './Button';
import { BugReportBubble } from './BugReportBubble';
import { isAnyModalOpen } from './modalStack';
import { Modal } from './Modal';
import { QueueTodoLauncher } from './QueueTodoLauncher';
import { useQueueTodo } from '../hooks/useQueueTodo';
import { NavDot, NavPill, type NavDotTone } from './sidebar/NavMarks';
import { EmbeddedCameraProvider } from '../contexts/EmbeddedCameraContext';


// Sidebar groups (for visual section dividers + labels). Group membership
// is item-level; the renderer injects a divider whenever an item's group
// differs from the previous item's group. Drag-drop is constrained: items
// can be reordered only within their own group, and whole groups can be
// reordered by dragging the group header. Cross-group item drops are
// refused — the visual indicator hides and `handleDrop` returns without
// mutating the order.
export type NavGroup = 'operations' | 'workshop' | 'resources' | 'care' | 'system';

interface NavItem {
  id: string;
  to: string;
  // Either a Lucide icon or one of our BrandIcons — both render with a
  // className-only contract, so a structural component type covers both.
  icon: LucideIcon | React.ComponentType<{ className?: string }>;
  labelKey: string; // Translation key
  group: NavGroup;
  // Sub-entries under a toggle (expanded) or in a flyout (icon rail). The item
  // keeps its own `to` and id — start page, number keys and the saved order read those.
  children?: NavChild[];
}

// Maintenance's wrench, mirrored about its vertical axis: its head faces the other way from Lucide's.
// Only the glyph turns – the state dot beside it, in the icon's wrapper, keeps its corner.
function MaintenanceIcon({ className = '' }: { className?: string }) {
  return <Wrench className={`${className} -scale-x-100`} />;
}

// Default-order list defines both the order AND the group structure. Every
// item lives in exactly one group; the renderer (below) injects a divider
// + group label between items when the group changes. Order within each
// group is by typical operator visit-frequency.
export const defaultNavItems: NavItem[] = [
  // Operations — live status + history of the farm
  { id: 'printers', to: '/', icon: Printer, labelKey: 'nav.printers', group: 'operations' },
  { id: 'queue', to: '/queue', icon: Calendar, labelKey: 'nav.queue', group: 'operations' },
  { id: 'archives', to: '/archives', icon: Archive, labelKey: 'nav.archives', group: 'operations' },
  { id: 'stats', to: '/stats', icon: BarChart3, labelKey: 'nav.stats', group: 'operations' },
  // Workshop — what to print
  { id: 'projects', to: '/projects', icon: FolderKanban, labelKey: 'nav.projects', group: 'workshop', children: [
    { id: 'orders', to: '/projects', labelKey: 'projects.tabs.orders', match: /^\/projects(\/|$)/, badge: 'activeOrders', permission: 'orders:read' },
    { id: 'products', to: '/products', labelKey: 'projects.tabs.products', match: /^\/products(\/|$)/, badge: 'draftProducts', permission: 'products:read' },
    { id: 'customers', to: '/customers', labelKey: 'projects.tabs.customers', match: /^\/customers(\/|$)/, permission: 'customers:read' },
    { id: 'stock', to: '/stock', labelKey: 'projects.tabs.stock', match: /^\/stock(\/|$)/, badge: 'stockBelowMin', permission: 'stock:read' },
  ] },
  { id: 'files', to: '/files', icon: FolderOpen, labelKey: 'nav.files', group: 'workshop' },
  // The id is from when the page was MakerWorld's alone: saved sidebar orders and hidden items still apply.
  { id: 'makerworld', to: '/model-sources', icon: Globe, labelKey: 'nav.modelSources', group: 'workshop' },
  // Resources — consumables + slicer presets
  { id: 'inventory', to: '/inventory', icon: Disc3, labelKey: 'nav.inventory', group: 'resources' },
  { id: 'profiles', to: '/profiles', icon: Cloud, labelKey: 'nav.profiles', group: 'resources' },
  // Care — long-term printer health
  // With «Extended maintenance» on it gains MAINTENANCE_CHILDREN (same id and `to`); off, one link.
  { id: 'maintenance', to: '/maintenance', icon: MaintenanceIcon, labelKey: 'nav.maintenance', group: 'care' },
  { id: 'firmware', to: '/firmware', icon: Cpu, labelKey: 'nav.firmware', group: 'care' },
  // System — account-level configuration
  { id: 'notifications', to: '/notifications', icon: Bell, labelKey: 'nav.notifications', group: 'system' },
  { id: 'system', to: '/system', icon: Info, labelKey: 'nav.system', group: 'system' },
  { id: 'settings', to: '/settings', icon: Settings, labelKey: 'nav.settings', group: 'system' },
];

// Maintenance's second level while the farm keeps the downtime journal (spec maintenance-downtime §4).
const MAINTENANCE_CHILDREN: NavChild[] = [
  { id: 'overview', to: '/maintenance', labelKey: 'nav.maintenanceOverview', match: /^\/maintenance\/?$/, badge: 'maintenanceTasks' },
  { id: 'downtime', to: '/maintenance/downtime', labelKey: 'nav.downtime', match: /^\/maintenance\/downtime(\/|$)/, badge: 'recordsWithoutCause', permission: 'maintenance:read' },
  { id: 'spareParts', to: '/maintenance/spare-parts', labelKey: 'nav.spareParts', match: /^\/maintenance\/spare-parts(\/|$)/, badge: 'sparePartsBelowMin', permission: 'spare_parts:read' },
];

// A count on a sidebar row: its number (or «!»), its colour and what its hint says.
type CountMark = { value: number | '!'; tone: NavDotTone; hint: string };

// The compact header's bell keeps its round badge; its colour is the sidebar count's.
const BELL_TONE: Record<NavDotTone, string> = {
  red: 'bg-red-500 text-white',
  yellow: 'bg-yellow-500 text-black',
  green: 'bg-bambu-green text-white',
};

// The state dot a sidebar entry carries on its icon's top-right corner (Printers: a plate waits to be
// cleared; the queue; Maintenance) – the same in the open panel and on the icon rail. A sidebar
// count never reaches the rail: whoever wants the number opens the panel.
function NavAttentionDot({ id, severity, title, stale }: {
  id: string; severity: 'error' | 'paused'; title: string; stale: boolean;
}) {
  const { t } = useTranslation();
  return (
    <NavDot
      tone={severity === 'error' ? 'red' : 'yellow'}
      hint={`${title}${stale ? ` · ${t('queueOperator.stale')}` : ''}`}
      testId={`nav-attention-${id}`}
      className="absolute -top-0.5 -right-0.5"
    />
  );
}

// One-shot legacy default order (pre-grouping cycle). If localStorage
// still carries this exact array, the user never reordered the sidebar
// manually — switch them to the new grouped default. Users who DID
// reorder keep their custom order; the renderer will inject group
// dividers based on each item's ``group`` field, which produces a
// "groups follow your reorder" effect that's surprising but accurate.
const LEGACY_DEFAULT_ORDER = [
  'printers', 'archives', 'queue', 'stats', 'profiles',
  'maintenance', 'projects', 'inventory', 'files', 'makerworld',
  'notifications', 'settings',
];

// Pre-`system` grouped default (operators on the previous cycle's grouped
// order, before the System info menu item was promoted from a bottom icon
// into a real sidebar entry). Same migration treatment as LEGACY_DEFAULT_ORDER.
const LEGACY_GROUPED_ORDER_PRE_SYSTEM = [
  'printers', 'queue', 'archives', 'stats',
  'projects', 'files', 'makerworld',
  'inventory', 'profiles',
  'maintenance',
  'notifications', 'settings',
];

function arraysEqual(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((v, i) => v === b[i]);
}

// Get unified sidebar order from localStorage
function getSidebarOrder(): string[] {
  const stored = localStorage.getItem('sidebarOrder');
  if (stored) {
    try {
      const parsed = JSON.parse(stored);
      if (
        Array.isArray(parsed) &&
        (arraysEqual(parsed, LEGACY_DEFAULT_ORDER) || arraysEqual(parsed, LEGACY_GROUPED_ORDER_PRE_SYSTEM))
      ) {
        // Legacy default — operator never customised. Return the new
        // grouped default so they see the cleaner ordering on next load.
        const newDefault = defaultNavItems.map(i => i.id);
        localStorage.setItem('sidebarOrder', JSON.stringify(newDefault));
        return newDefault;
      }
      return parsed;
    } catch {
      return defaultNavItems.map(i => i.id);
    }
  }
  return defaultNavItems.map(i => i.id);
}

// Save unified sidebar order to localStorage
function saveSidebarOrder(order: string[]) {
  localStorage.setItem('sidebarOrder', JSON.stringify(order));
}

// Check if an ID is an external link
function isExternalLinkId(id: string): boolean {
  return id.startsWith('ext-');
}

// Get default view from localStorage
export function getDefaultView(): string {
  return localStorage.getItem('defaultView') || '/';
}

// Save default view to localStorage
export function setDefaultView(path: string) {
  localStorage.setItem('defaultView', path);
}

// External links surfaced in the sidebar footer + on the logo.
const TELEGRAM_SUPPORT_URL = 'https://t.me/+3KQl2uNtOwo3NTgy';
const TELEGRAM_SUPPORT_NAME = 'BamDude Friends Forum';
const DOCS_URL = 'https://docs.bamdude.top/';
const LANDING_URL = 'https://bamdude.top/';

export function Layout() {
  const navigate = useNavigate();
  const location = useLocation();
  const { mode, resolvedMode, toggleMode } = useTheme();
  const { t } = useTranslation();
  // Theme toggle cycles dark → light → system; the icon/tooltip name the NEXT
  // mode in the cycle so the button previews what a click will do.
  const ThemeIcon = { dark: Sun, light: Monitor, system: Moon }[mode];
  const themeSwitchTitle = t({ dark: 'nav.switchToLight', light: 'nav.switchToSystem', system: 'nav.switchToDark' }[mode]);
  const isSidebarCompact = useIsSidebarCompact();
  // WS-13 E7 (final review): <main> is no scroll box, so a page's `sticky` bar sticks to the
  // WINDOW — where the fixed compact header (h-14) covers the top. Its height is said ONCE, as
  // `--app-top` on the document: every page-level sticky offsets by it, and index.css makes it
  // the document's scroll padding, so a scrolled-to or focused element never lands under it.
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.style.setProperty('--app-top', isSidebarCompact ? '3.5rem' : '0px');
    return () => {
      root.style.removeProperty('--app-top');
    };
  }, [isSidebarCompact]);

  // Bug-report panel state lives here because the trigger MOVES. Below the
  // sidebar-compact breakpoint the floating disc is replaced by a button in
  // the compact header: the bottom-right corner is the most contended region
  // in the app — the Profiles scroll-to-top button, the floating camera window
  // and its resize handle, bulk-selection toolbars and per-card action buttons
  // all live there — and a fixed 48px disc sits on top of whichever of them
  // happens to be underneath. Moving out of the corner is the only fix that
  // covers in-flow content as well as fixed overlays.
  //
  // ⚠️ Not a hide switch: the bubble is the only entry to the report form, and
  // that form runs the printer diagnostic, the log scan and the debug capture.
  // Hiding it yields reports with nothing attached.
  const [bugReportOpen, setBugReportOpen] = useState(false);
  // A bug-report recording survives its panel being closed (upstream #2847).
  // The floating disc shows that itself; the compact header's button and the
  // debug-logging banner need telling.
  const [bugReportLogging, setBugReportLogging] = useState(false);
  // Re-render Layout (and downstream pages) when the color catalog finishes loading
  // so cached getColorName() results refresh from HSL fallback to catalog names.
  useColorCatalogVersion();
  // Unknown-spool prompt — surfaces a confirmation modal when the AMS reports a
  // tag with no inventory match (only when `auto_add_unknown_rfid` is off).
  const unknownSpool = useUnknownTagPrompt();
  const { user, authEnabled, logout, hasPermission } = useAuth();
  const { showToast } = useToast();
  const [showChangePasswordModal, setShowChangePasswordModal] = useState(false);
  const [changePasswordData, setChangePasswordData] = useState({ currentPassword: '', newPassword: '', confirmPassword: '' });
  const [changePasswordLoading, setChangePasswordLoading] = useState(false);
  const [sidebarExpanded, setSidebarExpanded] = useState(() => {
    const stored = localStorage.getItem('sidebarExpanded');
    return stored !== 'false';
  });
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const [showShortcuts, setShowShortcuts] = useState(false);
  const [showSwitchbar, setShowSwitchbar] = useState(false);
  const [showSensors, setShowSensors] = useState(false);
  // Hover intent for the two sidebar popovers — see useHoverIntent for why the
  // close is delayed and why it belongs above the popover rather than inside it.
  const sensorsHover = useHoverIntent(setShowSensors);
  const switchbarHover = useHoverIntent(setShowSwitchbar);
  const canInstall = useInstallPrompt() !== null;
  const [sidebarOrder, setSidebarOrder] = useState<string[]>(getSidebarOrder);
  const [draggedId, setDraggedId] = useState<string | null>(null);
  const [dragOverId, setDragOverId] = useState<string | null>(null);
  const hasRedirected = useRef(false);
  const [dismissedUpdateVersion, setDismissedUpdateVersion] = useState<string | null>(() =>
    sessionStorage.getItem('dismissedUpdateVersion')
  );
  const [plateDetectionAlert, setPlateDetectionAlert] = useState<{
    printer_id: number;
    printer_name: string;
    reason?: string;
    message: string;
  } | null>(null);

  // Check for updates
  const { data: versionInfo } = useQuery({
    queryKey: ['version'],
    queryFn: api.getVersion,
    staleTime: Infinity,
  });

  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    staleTime: 5 * 60 * 1000, // 5 minutes
  });

  // Fetch default sidebar order via a public endpoint (no settings:read needed)
  const { data: defaultSidebarData } = useQuery({
    queryKey: ['default-sidebar-order'],
    queryFn: api.getDefaultSidebarOrder,
    staleTime: 5 * 60 * 1000, // 5 minutes
  });

  // Apply admin default sidebar order once per user (skipped if already applied).
  // Uses a per-user localStorage flag to prevent re-application.
  useEffect(() => {
    const defaultOrder = defaultSidebarData?.default_sidebar_order;
    if (!defaultOrder) return;
    // Wait for auth state to settle before applying to avoid double-execution
    if (authEnabled && !user) return;
    const appliedKey = user ? `sidebarDefaultApplied_${user.id}` : 'sidebarDefaultApplied';
    if (localStorage.getItem(appliedKey)) return;
    try {
      const parsed = JSON.parse(defaultOrder);
      const orderArr = Array.isArray(parsed) ? parsed : parsed.order;
      if (!Array.isArray(orderArr) || orderArr.length === 0) return;
      // Filter to valid sidebar item IDs only
      const validIds = new Set(defaultNavItems.map(i => i.id));
      const filtered = orderArr.filter((id: string) => typeof id === 'string' && (validIds.has(id) || isExternalLinkId(id)));
      if (filtered.length > 0) {
        setSidebarOrder(filtered);
        saveSidebarOrder(filtered);
        localStorage.setItem(appliedKey, '1');
      }
    } catch (e) {
      console.error('Failed to apply default sidebar order:', e);
    }
  }, [defaultSidebarData?.default_sidebar_order, setSidebarOrder, user, authEnabled]);

  const { data: updateCheck } = useQuery({
    queryKey: ['updateCheck'],
    queryFn: api.checkForUpdates,
    enabled: settings?.check_updates !== false,
    staleTime: 60 * 60 * 1000, // 1 hour
    refetchInterval: 60 * 60 * 1000, // Check every hour
  });

  // Fetch external links for sidebar
  const { data: externalLinks } = useQuery({
    queryKey: ['external-links'],
    queryFn: api.getExternalLinks,
    // Like the queue badge: the apps behind the links report counts (N45).
    refetchInterval: 30_000,
  });

  // Fetch smart plugs to check for switchbar items
  const { data: smartPlugs } = useQuery({
    queryKey: ['smart-plugs'],
    queryFn: api.getSmartPlugs,
    staleTime: 30 * 1000, // 30 seconds
  });

  const hasSwitchbarPlugs = smartPlugs?.some(p => p.show_in_switchbar) ?? false;

  // Conditions, reachable from any page. The group headers that used to carry
  // them exist only on the printers page, and only while it is grouped by
  // location -- which made them unreachable exactly when somebody wanted them.
  const maySeeSensors = hasPermission('smart_sensors:read');
  const { data: sensorList } = useQuery({
    queryKey: ['zigbee-sensors'],
    queryFn: api.getZigbeeSensors,
    staleTime: 30 * 1000,
    enabled: maySeeSensors,
  });
  const hasSensors = (sensorList?.sensors.length ?? 0) > 0;

  // Check debug logging state
  const { data: debugLoggingState } = useQuery({
    queryKey: ['debugLogging'],
    queryFn: supportApi.getDebugLoggingState,
    staleTime: 60 * 1000, // 1 minute
    refetchInterval: 60 * 1000, // Refresh every minute
  });

  // Check developer LAN mode warnings
  const { data: devModeWarnings } = useQuery({
    queryKey: ['developer-mode-warnings'],
    queryFn: api.getDeveloperModeWarnings,
    staleTime: 10 * 1000,
    refetchInterval: 30 * 1000,
    refetchOnWindowFocus: true,
  });

  // The shell needs counts, never full queue rows. Keep each permission domain
  // separate: a read-own queue user may not read the auto queue at all.
  const canReadQueue = !authEnabled || (!!user && (hasPermission('queue:read_all') || hasPermission('queue:read_own')));
  const canReadAutoQueue = !authEnabled || (!!user && hasPermission('queue:read'));
  const queueStatus = useQueueStatus(true);
  // What the waiting queues need a person for (upstream #3615, G02 N15): asked here so the button takes a
  // place only while the list holds something.
  const todoCount = useQueueTodo().data?.count ?? 0;
  const maintenanceAttention = useMaintenanceAttention();
  const { data: queueSummary, isError: queueSummaryError } = useQueueSummary(canReadQueue);
  const { data: autoQueueSummary, isError: autoQueueSummaryError } = useAutoQueuePendingSummary(canReadAutoQueue);
  const queueBadgeUnavailable = queueSummaryError || autoQueueSummaryError;
  const pendingQueueCount = (canReadQueue && !queueSummary) || (canReadAutoQueue && !autoQueueSummary)
    ? null
    : (queueSummary?.pending_count ?? 0) + (autoQueueSummary?.pending_count ?? 0);
  // Stopped AutoQueue jobs leave the pending count; they light the queue's red dot instead, so they are not missed.
  const autoQueueFailed = autoQueueSummary?.failed_count ?? 0;
  // The queue's count mark: green with the waiting jobs, yellow «!» when a count could not be read.
  const queuePendingParts = [
    canReadQueue ? t('nav.badge.queuePrinters', { count: queueSummary?.pending_count ?? 0 }) : null,
    canReadAutoQueue ? t('nav.badge.queueAuto', { count: autoQueueSummary?.pending_count ?? 0 }) : null,
  ].filter(Boolean);
  const queueCountMark: CountMark | null = queueBadgeUnavailable
    ? { value: '!', tone: 'yellow', hint: t('queue.summaryUnavailable') }
    : (pendingQueueCount ?? 0) > 0
      ? {
        value: pendingQueueCount ?? 0,
        tone: 'green',
        hint: `${t('nav.badge.queuePending', { count: pendingQueueCount ?? 0 })}${queuePendingParts.length ? ` (${queuePendingParts.join(', ')})` : ''}`,
      }
      : null;

  // The inbox belongs to whoever holds the permission; with auth off nothing is gated.
  const inboxVisible = !authEnabled || hasPermission('notifications:inbox');
  const { data: unread } = useInboxUnreadCount(inboxVisible);
  const unreadCount = unread?.count ?? 0;
  // Notifications' count, coloured by the worst unread: red with an error, yellow with a warning,
  // green otherwise; nothing once all is read.
  const inboxUnreadParts = [
    unread?.error ? t('nav.badge.inboxErrors', { count: unread.error }) : null,
    unread?.warning ? t('nav.badge.inboxWarnings', { count: unread.warning }) : null,
  ].filter(Boolean);
  const inboxMark: CountMark | null = unreadCount > 0
    ? {
      value: unreadCount,
      tone: levelTone({ error: !!unread?.error, warning: !!unread?.warning }),
      hint: `${t('nav.badge.inboxUnread', { count: unreadCount })}${inboxUnreadParts.length ? ` (${inboxUnreadParts.join(', ')})` : ''}`,
    }
    : null;

  // The Workshop's badges — asked only by someone who reads one of their domains
  // (orders, products, stock: the server's own gate; customers carry no badge). A
  // masked figure arrives as null and, like a failed count, shows no badge: a hint,
  // not data (WS-13 E13 O12).
  const canSeeWorkshopBadges =
    !authEnabled || hasPermission('orders:read') || hasPermission('products:read') || hasPermission('stock:read');
  const { data: navBadges } = useWorkshopBadges(canSeeWorkshopBadges);
  // «Extended maintenance»: Maintenance gets its second level, and the journal's count is asked
  // only while the farm keeps it and the caller may read it.
  const extendedMaintenance = settings?.extended_maintenance_enabled === true;
  const { data: downtimeSummary } = useDowntimeSummary(
    extendedMaintenance && (!authEnabled || hasPermission('maintenance:read')),
  );
  const { data: sparePartsSummary } = useSparePartsSummary(
    extendedMaintenance && (!authEnabled || hasPermission('spare_parts:read')),
  );
  // The overview counts the tasks to do – overdue and due soon – red with one overdue, else
  // yellow: the colours of the section's dot. A summary that did not refresh keeps its last count.
  const tasksOverdue = maintenanceAttention.data?.total_due ?? 0;
  const tasksDueSoon = maintenanceAttention.data?.total_warning ?? 0;
  const maintenanceTasksParts = [
    tasksOverdue ? t('nav.badge.maintenanceOverdue', { count: tasksOverdue }) : null,
    tasksDueSoon ? t('nav.badge.maintenanceDueSoon', { count: tasksDueSoon }) : null,
  ].filter(Boolean);
  const maintenanceTasks: NavCountMark | null = tasksOverdue + tasksDueSoon > 0
    ? {
      count: tasksOverdue + tasksDueSoon,
      tone: levelTone({ error: tasksOverdue > 0, warning: tasksDueSoon > 0 }),
      hint: `${t('nav.badge.maintenanceTasks', { count: tasksOverdue + tasksDueSoon })} (${maintenanceTasksParts.join(', ')})`
        + (maintenanceAttention.isError ? ` · ${t('queueOperator.stale')}` : ''),
    }
    : null;
  const workshopBadges: NavBadges = {
    maintenanceTasks,
    activeOrders: navBadges?.active_orders ?? 0,
    draftProducts: navBadges?.draft_products ?? 0,
    stockBelowMin: navBadges?.stock_below_min ?? 0,
    recordsWithoutCause: downtimeSummary?.without_cause ?? 0,
    sparePartsBelowMin: sparePartsSummary?.below_minimum ?? 0,
  };

  // Check if any printer with pending queue items needs plate clearing
  const queuePrinterIds = useMemo(() => {
    const ids = new Set<number>();
    queueSummary?.groups.forEach(group => {
      if (group.pending_count > 0 && group.printer_id) ids.add(group.printer_id);
    });
    return Array.from(ids);
  }, [queueSummary]);

  const printerStatusQueries = useQueries({
    queries: queuePrinterIds.map(id => ({
      queryKey: ['printerStatus', id],
      queryFn: ({ signal }) => api.getPrinterStatus(id, signal),
      staleTime: 30 * 1000, // WebSocket keeps this warm
    })),
  });

  const needsClearPlate = printerStatusQueries.some(result => {
    const status = result.data;
    if (!status) return false;
    return (status.state === 'FINISH' || status.state === 'FAILED') && !!status.awaiting_plate_clear;
  });

  // Calculate debug duration client-side for real-time updates
  const [debugDuration, setDebugDuration] = useState<number | null>(null);
  useEffect(() => {
    if (!debugLoggingState?.enabled || !debugLoggingState.enabled_at) {
      setDebugDuration(null);
      return;
    }
    const enabledAt = parseUTCDate(debugLoggingState.enabled_at)?.getTime() ?? Date.now();
    const updateDuration = () => {
      setDebugDuration(Math.floor((Date.now() - enabledAt) / 1000));
    };
    updateDuration();
    const interval = setInterval(updateDuration, 1000);
    return () => clearInterval(interval);
  }, [debugLoggingState?.enabled, debugLoggingState?.enabled_at]);

  // Build the unified sidebar items list - memoized to prevent re-renders
  const navItemsMap = useMemo(
    () => new Map(defaultNavItems.map(item => [
      item.id,
      item.id === 'maintenance' && extendedMaintenance ? { ...item, children: MAINTENANCE_CHILDREN } : item,
    ])),
    [extendedMaintenance],
  );
  const extLinksMap = useMemo(() => new Map((externalLinks || []).map(link => [`ext-${link.id}`, link])), [externalLinks]);

  // Compute the ordered sidebar: include stored order + any new items
  // Hide nav items the user doesn't have read permission for
  const orderedSidebarIds = (() => {
    const result: string[] = [];
    const seen = new Set<string>();

    // Map nav item IDs to the permission(s) required to see them. Resources
    // that ship in three tiers (legacy `*:read` + granular `*:read_own` /
    // `*:read_all`) list all three: the default Operators group is seeded
    // with `_own` only (A2 m091), so gating on the legacy alone hides the
    // entry from every non-admin even though the API accepts their request
    // (#1755). Our extra firmware/system entries stay single-permission.
    const navPermissions: Record<string, Permission | Permission[]> = {
      archives: ['archives:read', 'archives:read_own', 'archives:read_all'],
      queue: ['queue:read', 'queue:read_own', 'queue:read_all'],
      stats: 'stats:read',
      profiles: 'kprofiles:read',
      maintenance: 'maintenance:read',
      projects: ['orders:read', 'products:read', 'customers:read', 'stock:read'],
      inventory: 'inventory:read',
      files: ['library:read', 'library:read_own', 'library:read_all'],
      makerworld: ['makerworld:view', 'manyfold:view'],
      firmware: 'firmware:read',
      settings: 'settings:read',
      notifications: 'notifications:inbox',
      system: 'system:read',
    };

    const isHidden = (id: string) => {
      if (authEnabled && id in navPermissions) {
        const required = navPermissions[id];
        const granted = Array.isArray(required)
          ? required.some((p) => hasPermission(p))
          : hasPermission(required);
        if (!granted) return true;
      }
      return false;
    };

    // Add items in stored order
    for (const id of sidebarOrder) {
      if (isHidden(id)) continue;
      if (navItemsMap.has(id) || extLinksMap.has(id)) {
        result.push(id);
        seen.add(id);
      }
    }

    // Add any new internal nav items not in stored order
    // A new item lands right after its default predecessor when that one is
    // shown, so it joins its own group instead of trailing the last one.
    defaultNavItems.forEach((item, index) => {
      if (isHidden(item.id) || seen.has(item.id)) return;
      const before = index > 0 ? result.indexOf(defaultNavItems[index - 1].id) : -1;
      if (before === -1) result.push(item.id);
      else result.splice(before + 1, 0, item.id);
      seen.add(item.id);
    });

    // Add any new external links not in stored order. Default insertion
    // point puts the legacy ``external`` bucket immediately BEFORE the
    // ``system`` group instead of after — newly-added links are visible
    // rather than buried at the bottom. Links with an explicit
    // ``nav_group`` (operator picked one in AddExternalLinkModal) slot
    // in at the end of that group's existing run so the renderer doesn't
    // produce duplicate group dividers.
    const groupOrder: (NavGroup | 'external')[] = [
      'operations', 'workshop', 'resources', 'care', 'external', 'system',
    ];
    const resolveGroupForId = (id: string): NavGroup | 'external' => {
      if (id.startsWith('ext-')) {
        const link = (externalLinks || []).find(l => `ext-${l.id}` === id);
        const ng = link?.nav_group;
        return (ng === 'operations' || ng === 'workshop' || ng === 'resources' || ng === 'care' || ng === 'system' || ng === 'external')
          ? ng
          : 'external';
      }
      return navItemsMap.get(id)?.group ?? 'operations';
    };
    for (const link of externalLinks || []) {
      const extId = `ext-${link.id}`;
      if (seen.has(extId)) continue;
      const linkGroup = (link.nav_group as NavGroup | 'external' | undefined) || 'external';
      let insertIdx = -1;
      // Prefer "at the end of existing same-group run".
      for (let i = result.length - 1; i >= 0; i--) {
        if (resolveGroupForId(result[i]) === linkGroup) {
          insertIdx = i + 1;
          break;
        }
      }
      // First item in this group → use canonical group order to find slot.
      if (insertIdx === -1) {
        const linkGroupIdx = groupOrder.indexOf(linkGroup);
        const laterIdx = result.findIndex(id => {
          const g = resolveGroupForId(id);
          const gIdx = groupOrder.indexOf(g);
          return gIdx > linkGroupIdx;
        });
        insertIdx = laterIdx === -1 ? result.length : laterIdx;
      }
      result.splice(insertIdx, 0, extId);
      seen.add(extId);
    }

    return result;
  })();

  // Drag-handler helpers. Sidebar ordering is constrained: an item can
  // only swap with another item in the SAME group; whole groups can be
  // reordered by dragging the group header. Cross-group item drops are
  // refused at handleDragOver (no visual indicator) and rejected in
  // handleDrop. Group ids carry a `group:` prefix in drag-state so the
  // existing draggedId / dragOverId can route both modes.
  const GROUP_DRAG_PREFIX = 'group:';
  const isGroupDragId = (id: string | null): boolean => !!id && id.startsWith(GROUP_DRAG_PREFIX);
  const stripGroupDragId = (id: string): NavGroup | 'external' =>
    id.slice(GROUP_DRAG_PREFIX.length) as NavGroup | 'external';
  const getItemGroup = (id: string): NavGroup | 'external' => {
    if (isExternalLinkId(id)) {
      // External link's group is operator-configurable (see
      // AddExternalLinkModal). Falls back to the legacy ``external``
      // bucket when ``nav_group`` is missing or invalid.
      const link = extLinksMap.get(id);
      const ng = link?.nav_group;
      if (ng === 'operations' || ng === 'workshop' || ng === 'resources' || ng === 'care' || ng === 'system' || ng === 'external') {
        return ng;
      }
      return 'external';
    }
    return navItemsMap.get(id)?.group ?? 'operations';
  };

  // True when dragging X over Y should NOT show the drop-here indicator
  // (cross-group item, or item↔group mix).
  const isDropForbidden = (draggedId: string, targetId: string): boolean => {
    if (draggedId === targetId) return true;
    const dGroup = isGroupDragId(draggedId);
    const tGroup = isGroupDragId(targetId);
    if (dGroup !== tGroup) return true; // group↔item mix
    if (!dGroup) {
      // Item-to-item: require same group.
      return getItemGroup(draggedId) !== getItemGroup(targetId);
    }
    // Group-to-group: never forbidden (different groups by construction).
    return stripGroupDragId(draggedId) === stripGroupDragId(targetId);
  };

  const handleDragStart = (e: React.DragEvent, id: string) => {
    setDraggedId(id);
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', id);
  };

  const handleDragOver = (e: React.DragEvent, id: string) => {
    e.preventDefault();
    if (draggedId && isDropForbidden(draggedId, id)) {
      e.dataTransfer.dropEffect = 'none';
      setDragOverId(null);
      return;
    }
    e.dataTransfer.dropEffect = 'move';
    setDragOverId(id);
  };

  const handleDragLeave = () => {
    setDragOverId(null);
  };

  const handleDrop = (e: React.DragEvent, targetId: string) => {
    e.preventDefault();
    if (draggedId === null || isDropForbidden(draggedId, targetId)) {
      setDraggedId(null);
      setDragOverId(null);
      return;
    }

    const currentOrder = [...orderedSidebarIds];

    if (isGroupDragId(draggedId) && isGroupDragId(targetId)) {
      // Group-to-group reorder: extract every item of source group,
      // re-insert as one block at the target group's first position.
      const srcGroup = stripGroupDragId(draggedId);
      const tgtGroup = stripGroupDragId(targetId);
      const srcItems = currentOrder.filter((id) => getItemGroup(id) === srcGroup);
      const rest = currentOrder.filter((id) => getItemGroup(id) !== srcGroup);
      const tgtFirstIdx = rest.findIndex((id) => getItemGroup(id) === tgtGroup);
      if (srcItems.length === 0 || tgtFirstIdx === -1) {
        setDraggedId(null);
        setDragOverId(null);
        return;
      }
      const newOrder = [...rest.slice(0, tgtFirstIdx), ...srcItems, ...rest.slice(tgtFirstIdx)];
      setSidebarOrder(newOrder);
      saveSidebarOrder(newOrder);
    } else {
      // Item-to-item within same group (forbidden case already filtered).
      const draggedIndex = currentOrder.indexOf(draggedId);
      const targetIndex = currentOrder.indexOf(targetId);
      if (draggedIndex === -1 || targetIndex === -1) {
        setDraggedId(null);
        setDragOverId(null);
        return;
      }
      currentOrder.splice(draggedIndex, 1);
      currentOrder.splice(targetIndex, 0, draggedId);
      setSidebarOrder(currentOrder);
      saveSidebarOrder(currentOrder);
    }

    setDraggedId(null);
    setDragOverId(null);
  };

  const handleDragEnd = () => {
    setDraggedId(null);
    setDragOverId(null);
  };

  // One entry's drag wiring + drop indicator — shared by internal items,
  // external links and a parent with children (which drags as ONE entry).
  const dragPropsFor = (id: string) => ({
    draggable: true,
    onDragStart: (e: React.DragEvent) => handleDragStart(e, id),
    onDragOver: (e: React.DragEvent) => handleDragOver(e, id),
    onDragLeave: handleDragLeave,
    onDrop: (e: React.DragEvent) => handleDrop(e, id),
    onDragEnd: handleDragEnd,
    className: `relative ${draggedId === id ? 'opacity-50' : ''} ${
      dragOverId === id && draggedId !== id
        ? 'before:absolute before:left-0 before:right-0 before:top-0 before:h-0.5 before:bg-bambu-green'
        : ''
    }`,
  });

  // Show update banner if update available and not dismissed for this version.
  // HA-addon installs are suppressed — the HA Supervisor surfaces its own
  // update notification natively, so our banner would be duplicate noise
  // linking to a page that just says "update via HA".
  const showUpdateBanner = updateCheck?.update_available &&
    updateCheck.latest_version &&
    updateCheck.latest_version !== dismissedUpdateVersion &&
    !updateCheck.is_ha_addon;

  const dismissUpdateBanner = () => {
    if (updateCheck?.latest_version) {
      sessionStorage.setItem('dismissedUpdateVersion', updateCheck.latest_version);
      setDismissedUpdateVersion(updateCheck.latest_version);
    }
  };

  // Redirect to the default view on initial load — MOUNT-ONLY on purpose.
  // "Printers" is the index route (`to: '/'`), so this effect cannot key off
  // every pathname change: a deliberate click on Printers is a navigation to
  // `/` and was being swallowed by the redirect, landing the user on their
  // default view instead. It bit exactly once per page load (the ref) and was
  // invisible to anyone whose default view IS Printers (the `!== '/'` guard),
  // which is why it survived so long. The question here is "where did the user
  // ENTER the app", asked once, not "are we at `/` right now".
  useEffect(() => {
    if (hasRedirected.current || location.pathname !== '/') return;
    const defaultView = getDefaultView();
    if (defaultView !== '/') {
      hasRedirected.current = true;
      navigate(defaultView, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    localStorage.setItem('sidebarExpanded', String(sidebarExpanded));
  }, [sidebarExpanded]);

  // Close compact drawer on navigation
  useEffect(() => {
    if (isSidebarCompact) {
      setMobileDrawerOpen(false);
    }
  }, [location.pathname, isSidebarCompact]);

  // Listen for plate detection warnings (objects on plate, print paused)
  // Only show to users with printers:control permission
  useEffect(() => {
    const handlePlateNotEmpty = (event: Event) => {
      // Only show alert to users who can control printers
      if (!hasPermission('printers:control')) {
        return;
      }
      const detail = (event as CustomEvent).detail;
      setPlateDetectionAlert({
        printer_id: detail.printer_id,
        printer_name: detail.printer_name,
        message: detail.message,
        reason: detail.reason,
      });
    };
    window.addEventListener('plate-not-empty', handlePlateNotEmpty);
    return () => window.removeEventListener('plate-not-empty', handlePlateNotEmpty);
  }, [hasPermission]);

  // A file dropped beside its drop zone must not open in the browser and take
  // the app with it. Only real file drags: in-app drags (queue cards, sidebar
  // items) carry their own dataTransfer types and keep their own handling.
  useEffect(() => {
    const swallowFileDrop = (e: DragEvent) => {
      if (e.dataTransfer?.types.includes('Files')) e.preventDefault();
    };
    window.addEventListener('dragover', swallowFileDrop);
    window.addEventListener('drop', swallowFileDrop);
    return () => {
      window.removeEventListener('dragover', swallowFileDrop);
      window.removeEventListener('drop', swallowFileDrop);
    };
  }, []);

  // Global keyboard shortcuts for navigation
  const handleKeyDown = useCallback((e: KeyboardEvent) => {
    const target = e.target as HTMLElement;
    // Ignore if typing in an input/textarea
    if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable) {
      return;
    }
    // Number-key navigation must not fire under a modal — the shortcuts page
    // has promised this since it was written; the stack makes it true.
    if (isAnyModalOpen()) {
      return;
    }

    // Number keys for navigation (1-9) - follows sidebar order including external links
    if (!e.metaKey && !e.ctrlKey && !e.altKey) {
      const keyNum = parseInt(e.key);
      if (keyNum >= 1 && keyNum <= orderedSidebarIds.length && keyNum <= 9) {
        const id = orderedSidebarIds[keyNum - 1];
        e.preventDefault();

        if (isExternalLinkId(id)) {
          // External link
          const extLink = extLinksMap.get(id);
          if (extLink?.open_in_new_tab) {
            window.open(extLink.url, '_blank', 'noopener,noreferrer');
          } else {
            const linkId = id.replace('ext-', '');
            navigate(`/external/${linkId}`);
          }
        } else {
          // Internal nav item
          const navItem = navItemsMap.get(id);
          if (navItem) {
            navigate(navItem.to);
          }
        }
        return;
      }

      switch (e.key) {
        case '?':
          e.preventDefault();
          setShowShortcuts(true);
          break;
      }
    }
  }, [navigate, orderedSidebarIds, navItemsMap, extLinksMap]);

  useEffect(() => {
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [handleKeyDown]);

  // The footer's icons as ONE list, so iconRows can lay them out by count.
  // Conditionals are folded in here rather than in the markup: an entry that
  // renders null would still occupy a slot and leave a gap in a line.
  const iconClass =
    'p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors text-bambu-gray-light hover:text-white';
  const footerIcons: React.ReactNode[] = [
    // The compact layout's header carries it; the drawer's footer would be a second copy.
    !isSidebarCompact && todoCount > 0 ? <QueueTodoLauncher key="todo" /> : null,
    maySeeSensors && hasSensors ? (
      // ⚠️ Open AND close live on the wrapper. The popover used to own its own
      // close, so hovering the icon and walking away left it up for good — the
      // only way to dismiss one was to move onto it and then off it again.
      <div className="relative" key="sensors" onMouseEnter={sensorsHover.enter} onMouseLeave={sensorsHover.leave}>
        <button
          onMouseEnter={sensorsHover.enter}
          className={`p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors ${
            showSensors ? 'text-bambu-green' : 'text-bambu-gray-light hover:text-white'
          }`}
          aria-label={t('settings.zigbee.sensors.title')} data-hint={t('settings.zigbee.sensors.title')}
        >
          <Thermometer className="w-5 h-5" />
        </button>
        {showSensors && (
          <SensorsPopover onClose={() => setShowSensors(false)} onPinnedChange={sensorsHover.setPinned} />
        )}
      </div>
    ) : null,
    hasSwitchbarPlugs ? (
      <div className="relative" key="switchbar" onMouseEnter={switchbarHover.enter} onMouseLeave={switchbarHover.leave}>
        <button
          onMouseEnter={switchbarHover.enter}
          className={`p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors ${
            showSwitchbar ? 'text-bambu-green' : 'text-bambu-gray-light hover:text-white'
          }`}
          aria-label={t('nav.smartSwitches', { defaultValue: 'Smart Switches' })} data-hint={t('nav.smartSwitches', { defaultValue: 'Smart Switches' })}
        >
          <Plug className="w-5 h-5" />
        </button>
        {showSwitchbar && (
          <SwitchbarPopover onClose={() => setShowSwitchbar(false)} onPinnedChange={switchbarHover.setPinned} />
        )}
      </div>
    ) : null,
    <button key="shortcuts" onClick={() => setShowShortcuts(true)} className={iconClass} aria-label={t('nav.keyboardShortcuts')} data-hint={t('nav.keyboardShortcuts')}>
      <Keyboard className="w-5 h-5" />
    </button>,
    <button key="theme" onClick={toggleMode} className={iconClass} aria-label={themeSwitchTitle} data-hint={themeSwitchTitle}>
      <ThemeIcon className="w-5 h-5" />
    </button>,
    <LanguageMenu key="language" className={iconClass} />,
    // The person's own things: the password and Connect slicer (N37).
    authEnabled && user ? (
      <AccountMenu
        key="account"
        className={iconClass}
        username={user.username}
        onChangePassword={() => setShowChangePasswordModal(true)}
      />
    ) : null,
    authEnabled && user ? (
      <button key="logout" onClick={logout} className={iconClass} aria-label={t('nav.logout', { defaultValue: 'Logout' })} data-hint={t('nav.logout', { defaultValue: 'Logout' })}>
        <LogOut className="w-5 h-5" />
      </button>
    ) : null,
    // Asked about rather than rendered blindly: it draws nothing when the
    // browser has no pending install, which is most sessions.
    canInstall ? <InstallAppButton key="install" /> : null,
    <a key="github" href="https://github.com/kainpl/bamdude" target="_blank" rel="noopener noreferrer" className={iconClass} aria-label={t('nav.viewOnGitHubIcon')} data-hint={t('nav.viewOnGitHubIcon')}>
      <GitHubIcon className="w-5 h-5" />
    </a>,
    <a key="docs" href={DOCS_URL} target="_blank" rel="noopener noreferrer" className={iconClass} aria-label={t('nav.docs')} data-hint={t('nav.docs')}>
      <BookOpen className="w-5 h-5" />
    </a>,
    <a key="telegram" href={TELEGRAM_SUPPORT_URL} target="_blank" rel="noopener noreferrer" className={iconClass} aria-label={`${t('nav.telegramSupport')} - ${TELEGRAM_SUPPORT_NAME}`} data-hint={`${t('nav.telegramSupport')} - ${TELEGRAM_SUPPORT_NAME}`}>
      <TelegramIcon className="w-5 h-5" />
    </a>,
  ].filter(Boolean);

  return (
    // The one floating camera window belongs to the app shell: opened on the
    // Printers page, it stays open on every page under this layout. It is
    // drawn after the shell, inside #root (inert under a modal) at z-40.
    <EmbeddedCameraProvider>
    <div className="flex min-h-screen">
      {/* Compact Header */}
      {isSidebarCompact && (
        <header className="fixed top-0 left-0 right-0 z-40 h-14 bg-bambu-dark-secondary border-b border-bambu-dark-tertiary flex items-center px-4">
          <button
            onClick={() => setMobileDrawerOpen(true)}
            className="p-2 -ml-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors"
            aria-label={t('nav.openMenu')}
          >
            <Menu className="w-6 h-6 text-white" />
          </button>
          <a
            href={LANDING_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="ml-3 inline-flex items-center"
            aria-label="BamDude" data-hint="BamDude"
          >
            <img
              src={resolvedMode === 'dark' ? '/img/brand/lockup-compact-on-dark.svg' : '/img/brand/lockup-compact-on-light.svg'}
              alt="BamDude"
              className="h-8 w-auto"
            />
          </a>
          <div className="ml-auto flex items-center gap-1">
            {todoCount > 0 && <QueueTodoLauncher />}
            {inboxVisible && (
              <NavLink
                to="/notifications"
                className="relative p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors"
                data-hint={t('nav.notifications')}
                aria-label={t('nav.notifications')}
              >
                <Bell className="w-5 h-5 text-white" />
                {inboxMark && (
                  <span
                    data-testid="header-inbox-badge" data-nav-mark data-hint={inboxMark.hint}
                    className={`absolute top-0.5 right-0.5 min-w-[18px] h-[18px] px-1 flex items-center justify-center text-[10px] font-bold rounded-full ${BELL_TONE[inboxMark.tone]}`}
                  >
                    {unreadCount > 99 ? '99+' : unreadCount}
                  </span>
                )}
              </NavLink>
            )}
            {/* Bug report — the compact-layout home of the floating bubble. */}
            <button
              onClick={() => setBugReportOpen(true)}
              className={`p-2 -mr-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors ${
                bugReportLogging ? 'text-amber-500' : 'text-red-500'
              }`}
              data-hint={bugReportLogging ? t('bugReport.resumeReport') : t('bugReport.title')}
              aria-label={bugReportLogging ? t('bugReport.resumeReport') : t('bugReport.title')}
            >
              <Bug className={`w-5 h-5 ${bugReportLogging ? 'animate-pulse' : ''}`} />
            </button>
          </div>
        </header>
      )}

      {/* Compact Drawer Backdrop */}
      {isSidebarCompact && mobileDrawerOpen && (
        // not-a-modal: drawer
        <div
          className="fixed inset-0 bg-black/50 backdrop-blur-sm z-40 transition-opacity"
          onClick={() => setMobileDrawerOpen(false)}
        />
      )}

      {/* Sidebar / Mobile Drawer */}
      {/* z-[49]: above the drawer's own backdrop and the header (both z-40),
          below the modal layer (z = 50 + stack position) — the drawer is
          inside #root, which the modal stack marks inert while a dialog is
          open, so a drawer painting over one would be visible but dead. */}
      <aside
        className={`bg-bambu-dark-secondary border-r border-bambu-dark-tertiary flex flex-col transition-all duration-300 ${
          isSidebarCompact
            ? `fixed inset-y-0 left-0 z-[49] w-72 transform ${mobileDrawerOpen ? 'translate-x-0' : '-translate-x-full'}`
            : `fixed inset-y-0 left-0 z-30 ${sidebarExpanded ? 'w-64' : 'w-16'}`
        }`}
      >
        {/* Logo (clickable — opens the public landing page in a new tab).
            Expanded: the compact lock-up (mark + wordmark, no tagline).
            Collapsed rail: the mark alone — the lock-up would clip mid-letter. */}
        <div className={`border-b border-bambu-dark-tertiary flex items-center justify-center ${isSidebarCompact || sidebarExpanded ? 'p-4' : 'p-2'}`}>
          <a
            href={LANDING_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center justify-center"
            aria-label="BamDude" data-hint="BamDude"
          >
            <img
              src={
                isSidebarCompact || sidebarExpanded
                  ? (resolvedMode === 'dark' ? '/img/brand/lockup-compact-on-dark.svg' : '/img/brand/lockup-compact-on-light.svg')
                  : (resolvedMode === 'dark' ? '/img/brand/mark-on-dark-64.png' : '/img/brand/mark-on-light-64.png')
              }
              alt="BamDude"
              className={isSidebarCompact || sidebarExpanded ? 'h-12 w-auto' : 'h-10 w-10'}
            />
          </a>
        </div>

        {/* Navigation */}
        <nav className={`flex-1 overflow-y-auto ${!isSidebarCompact && !sidebarExpanded ? 'px-0 py-2' : 'p-2'}`}>
          <ul className="space-y-2">
            {orderedSidebarIds.map((id, index) => {
              const isExternal = isExternalLinkId(id);
              // Group-divider injection: each item declares its group
              // (operations / workshop / resources / care / system).
              // External links land in their own ``external`` bucket so
              // user-added shortcuts get a clean separator from the
              // built-in nav. We render a divider before any item whose
              // group differs from the previous item's group — this
              // handles default ordering AND degrades gracefully when
              // the user drag-drop reorders cross-group (the divider
              // simply follows the new adjacency).
              // Group adjacency uses the same ``getItemGroup`` resolver as
              // the drag-and-drop validator so an external link that the
              // operator moved into e.g. ``workshop`` renders inside that
              // section instead of always getting the ``external`` bucket.
              const currentGroup = getItemGroup(id);
              const prevId = index > 0 ? orderedSidebarIds[index - 1] : null;
              const prevGroup: NavGroup | 'external' | null = prevId ? getItemGroup(prevId) : null;
              const showGroupHeader = currentGroup !== prevGroup;
              const groupLabel = showGroupHeader
                ? t(`nav.group.${currentGroup}`)
                : '';
              const showText = isSidebarCompact || sidebarExpanded;
              const groupDragId = `${GROUP_DRAG_PREFIX}${currentGroup}`;
              const groupHeader = !showGroupHeader ? null : showText ? (
                <li
                  draggable
                  onDragStart={(e) => handleDragStart(e, groupDragId)}
                  onDragOver={(e) => handleDragOver(e, groupDragId)}
                  onDragLeave={handleDragLeave}
                  onDrop={(e) => handleDrop(e, groupDragId)}
                  onDragEnd={handleDragEnd}
                  className={`relative select-none cursor-grab active:cursor-grabbing group/grp ${
                    draggedId === groupDragId ? 'opacity-50' : ''
                  } ${
                    dragOverId === groupDragId && draggedId !== groupDragId
                      ? 'before:absolute before:left-0 before:right-0 before:top-0 before:h-0.5 before:bg-bambu-green'
                      : ''
                  }`}
                  data-hint={t('nav.dragGroupHint')}
                >
                  <div className={`flex items-center gap-1 text-[10px] uppercase tracking-wider text-bambu-gray font-medium px-3 ${index === 0 ? 'pt-0' : 'pt-2'}`}>
                    <GripVertical className="w-3 h-3 opacity-0 group-hover/grp:opacity-50 -ml-1" />
                    <span>{groupLabel}</span>
                  </div>
                </li>
              ) : (
                <li className="pointer-events-none select-none">
                  <div className={`border-t border-bambu-dark-tertiary mx-2 ${index === 0 ? '' : 'mt-1'}`} />
                </li>
              );

              if (isExternal) {
                // Render external link
                const link = extLinksMap.get(id);
                if (!link) return null;

                const LinkIcon = link.custom_icon ? null : getIconByName(link.icon);
                // A count the app behind the link reports while it keeps reporting (N45), coloured by
                // the level it gave (m291): an error red, a warning yellow, else green.
                const linkBadge = link.badge_count ?? 0;
                const linkLevel = link.badge_level === 'error'
                  ? ` – ${t('nav.badge.appReportsError')}`
                  : link.badge_level === 'warning' ? ` – ${t('nav.badge.appReportsWarning')}` : '';
                const linkMark: CountMark | null = linkBadge > 0
                  ? {
                    value: linkBadge,
                    tone: levelTone({ error: link.badge_level === 'error', warning: link.badge_level === 'warning' }),
                    hint: `${t('nav.badge.externalLink', { name: link.name, count: linkBadge })}${linkLevel}`,
                  }
                  : null;
                const linkShowText = isSidebarCompact || sidebarExpanded;
                const linkActive = location.pathname === `/external/${link.id}`;
                // On the icon rail the count is a dot of its colour on the icon; with text, a pill at the row's edge.
                const linkIcon = (
                  <div className="relative" data-nav-icon>
                    {link.custom_icon ? (
                      <img
                        src={`/api/v1/external-links/${link.id}/icon`}
                        alt=""
                        className="w-5 h-5 flex-shrink-0"
                      />
                    ) : (
                      LinkIcon && <LinkIcon className="w-5 h-5 flex-shrink-0" />
                    )}
                    {!linkShowText && linkMark && (
                      <NavDot tone={linkMark.tone} hint={linkMark.hint} testId={`external-link-dot-${link.id}`} className="absolute -top-0.5 -right-0.5" />
                    )}
                  </div>
                );
                const linkLabel = linkShowText && (
                  <>
                    <span className="min-w-0 flex-1 truncate">{link.name}</span>
                    {linkMark && (
                      <NavPill value={linkMark.value} tone={linkMark.tone} onAccent={linkActive} hint={linkMark.hint} testId={`external-link-badge-${link.id}`} />
                    )}
                  </>
                );
                return (
                  <Fragment key={id}>
                  {groupHeader}
                  <li {...dragPropsFor(id)}>
                    {link.open_in_new_tab ? (
                      <a
                        href={link.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className={`relative flex items-center ${linkShowText ? 'gap-3 pl-4 pr-3' : 'justify-center px-2'} py-1.5 rounded-lg transition-colors group text-bambu-gray-light hover:bg-bambu-dark-tertiary hover:text-white`}
                        aria-label={!isSidebarCompact && !sidebarExpanded ? link.name : undefined}
                        data-hint={!isSidebarCompact && !sidebarExpanded ? link.name : undefined}
                      >
                        {sidebarExpanded && !isSidebarCompact && (
                          <GripVertical className="w-4 h-4 flex-shrink-0 opacity-0 group-hover:opacity-50 cursor-grab active:cursor-grabbing -ml-1" />
                        )}
                        {linkIcon}
                        {linkLabel}
                      </a>
                    ) : (
                      <NavLink
                        to={`/external/${link.id}`}
                        className={({ isActive }) =>
                          `flex items-center ${linkShowText ? 'gap-3 pl-4 pr-3' : 'justify-center px-2'} py-1.5 rounded-lg transition-colors group ${
                            isActive
                              ? 'bg-bambu-green text-white'
                              : 'text-bambu-gray-light hover:bg-bambu-dark-tertiary hover:text-white'
                          }`
                        }
                        aria-label={!isSidebarCompact && !sidebarExpanded ? link.name : undefined}
                        data-hint={!isSidebarCompact && !sidebarExpanded ? link.name : undefined}
                      >
                        {sidebarExpanded && !isSidebarCompact && (
                          <GripVertical className="w-4 h-4 flex-shrink-0 opacity-0 group-hover:opacity-50 cursor-grab active:cursor-grabbing -ml-1" />
                        )}
                        {linkIcon}
                        {linkLabel}
                      </NavLink>
                    )}
                  </li>
                  </Fragment>
                );
              } else {
                // Render internal nav item
                const navItem = navItemsMap.get(id);
                if (!navItem) return null;

                if (navItem.children) {
                  // Maintenance keeps its tasks-due dot on its icon when it has children (Extended maintenance).
                  const parentSeverity = id === 'maintenance'
                    ? maintenanceAttention.data?.total_due ? 'error' : maintenanceAttention.data?.total_warning ? 'paused' : 'none'
                    : 'none';
                  return (
                    <Fragment key={id}>
                      {groupHeader}
                      <NavParentItem
                        item={{
                          id,
                          icon: navItem.icon,
                          labelKey: navItem.labelKey,
                          // Each entry by its own read (WS-13 E13 O13): the section shows with any
                          // of them, and inside it only what the caller may open.
                          children: navItem.children.filter(
                            (child) => !authEnabled || !child.permission || hasPermission(child.permission),
                          ),
                        }}
                        expanded={showText}
                        showGrip={sidebarExpanded && !isSidebarCompact}
                        badges={workshopBadges}
                        liProps={dragPropsFor(id)}
                        attention={parentSeverity === 'none' ? undefined : (
                          <NavAttentionDot
                            id={id}
                            severity={parentSeverity}
                            title={t(parentSeverity === 'error' ? 'queueOperator.maintenanceDue' : 'queueOperator.maintenanceWarning')}
                            stale={maintenanceAttention.isError}
                          />
                        )}
                      />
                    </Fragment>
                  );
                }

                const { to, icon: Icon, labelKey } = navItem;
                const queueAttention = queueStatus.data?.attention;
                // A queue state that did not refresh is itself a yellow state; a known error stays red.
                const queueStale = queueStatus.isError;
                const severity = id === 'queue'
                  ? queueAttention === 'error' || autoQueueFailed > 0 ? 'error'
                    : queueAttention === 'paused' || queueStale ? 'paused' : 'none'
                  : id === 'maintenance' ? maintenanceAttention.data?.total_due ? 'error'
                    : maintenanceAttention.data?.total_warning ? 'paused' : 'none'
                  : id === 'printers' && needsClearPlate ? 'paused' : 'none';
                const dotTitle = id === 'printers' ? t('queueOperator.plateClear')
                  : id === 'maintenance' ? t(severity === 'error' ? 'queueOperator.maintenanceDue' : 'queueOperator.maintenanceWarning')
                  : [
                    queueAttention === 'error' ? t('queueOperator.queueError') : null,
                    autoQueueFailed > 0 ? t('queueOperator.autoQueueFailed', { count: autoQueueFailed }) : null,
                    queueAttention === 'paused' ? t('queueOperator.queuePaused') : null,
                    queueStale ? t(queueStatus.data ? 'queueOperator.queueStatusStale' : 'queueOperator.queueStatusUnavailable') : null,
                  ].filter(Boolean).join(' · ');
                // The queue's dot names its staleness itself; Maintenance's still appends it.
                const stale = id === 'maintenance' && maintenanceAttention.isError;
                const showDot = severity === 'error' || severity === 'paused';
                // A count on the row needs text. On the icon rail the queue shows its state dot alone, and
                // Notifications its count's colour as a dot on the icon.
                const ownMark = id === 'queue' ? queueCountMark : id === 'notifications' ? inboxMark : null;
                const countMark = showText ? ownMark : null;
                const railDot = !showText && id === 'notifications' ? ownMark : null;
                // NavLink's own prefix match, for the pill's colours on the accent.
                const rowActive = location.pathname === to || location.pathname.startsWith(`${to}/`);

                return (
                  <Fragment key={id}>
                  {groupHeader}
                  <li {...dragPropsFor(id)}>
                    <NavLink
                      to={to}
                      className={({ isActive }) =>
                        `relative flex w-full items-center ${showText ? 'gap-3 pl-4 pr-3' : 'justify-center px-2'} py-1.5 rounded-lg transition-colors group ${
                          isActive
                            ? 'bg-bambu-green text-white'
                            : 'text-bambu-gray-light hover:bg-bambu-dark-tertiary hover:text-white'
                        }`
                      }
                      aria-label={!isSidebarCompact && !sidebarExpanded ? t(labelKey) : undefined}
                      data-hint={id === 'queue' && queueStatus.isError ? `${t(labelKey)} · ${t(queueStatus.data ? 'queueOperator.stale' : 'queueOperator.attentionUnavailable')}`
                        : id === 'maintenance' && maintenanceAttention.isError ? `${t(labelKey)} · ${t(maintenanceAttention.data ? 'queueOperator.stale' : 'queueOperator.attentionUnavailable')}`
                        : !isSidebarCompact && !sidebarExpanded ? t(labelKey) : undefined}
                    >
                      {sidebarExpanded && !isSidebarCompact && (
                        <GripVertical className="w-4 h-4 flex-shrink-0 opacity-0 group-hover:opacity-50 cursor-grab active:cursor-grabbing -ml-1" />
                      )}
                      <div className="relative" data-nav-icon>
                        <Icon className="w-5 h-5 flex-shrink-0" />
                        {railDot && (
                          <NavDot tone={railDot.tone} hint={railDot.hint} testId={`nav-dot-${id}`} className="absolute -top-0.5 -right-0.5" />
                        )}
                        {showDot && <NavAttentionDot id={id} severity={severity} title={dotTitle} stale={stale} />}
                      </div>
                      {showText && <span className="min-w-0 flex-1 truncate">{t(labelKey)}</span>}
                      {countMark && (
                        <NavPill value={countMark.value} tone={countMark.tone} onAccent={rowActive} hint={countMark.hint} testId={`nav-count-${id}`} />
                      )}
                    </NavLink>
                  </li>
                  </Fragment>
                );
              }
            })}
          </ul>
        </nav>

        {/* Collapse toggle - hide on compact sidebar */}
        {!isSidebarCompact && (
          <button
            onClick={() => setSidebarExpanded(!sidebarExpanded)}
            className="p-2 mx-2 mb-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors text-bambu-gray-light hover:text-white flex items-center justify-center"
            aria-label={sidebarExpanded ? t('nav.collapseSidebar') : t('nav.expandSidebar')} data-hint={sidebarExpanded ? t('nav.collapseSidebar') : t('nav.expandSidebar')}
          >
            {sidebarExpanded ? (
              <ChevronLeft className="w-5 h-5" />
            ) : (
              <ChevronRight className="w-5 h-5" />
            )}
          </button>
        )}

        {/* Footer */}
        <div className="p-2 border-t border-bambu-dark-tertiary" data-testid="sidebar-footer">
          {isSidebarCompact || sidebarExpanded ? (
            <div className="flex flex-col gap-2 px-2">
              {/* One flow of footer icons, split into lines by iconRows:
                  at most five to a line, and never one or two stranded
                  underneath — see that helper for why CSS cannot do the
                  second part. The install button is asked about rather than
                  rendered blindly, because it draws nothing in most sessions
                  and would leave a hole in the count. */}
              {iconRows(footerIcons).map((row, index) => (
                <div key={index} className="flex items-center justify-center gap-1">
                  {row}
                </div>
              ))}

              {/* Bottom row: version */}
              <div className="flex items-center justify-center gap-2">
                <span className="text-sm text-bambu-gray">v{versionInfo?.version || '...'}</span>
                {updateCheck?.update_available && (
                  <button
                    onClick={() => navigate('/settings')}
                    className="flex items-center gap-1 text-xs text-bambu-green hover:text-bambu-green/80 transition-colors"
                    data-hint={t('nav.updateAvailable', { version: updateCheck.latest_version })}
                  >
                    <ArrowUpCircle className="w-4 h-4" />
                    <span>{t('nav.update')}</span>
                  </button>
                )}
              </div>
            </div>
          ) : (
            <div className="flex flex-col items-center gap-1">
              {todoCount > 0 && <QueueTodoLauncher />}
              {updateCheck?.update_available && (
                <button
                  onClick={() => navigate('/settings')}
                  className="p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors text-bambu-green hover:text-bambu-green/80"
                  aria-label={t('nav.updateAvailable', { version: updateCheck.latest_version })} data-hint={t('nav.updateAvailable', { version: updateCheck.latest_version })}
                >
                  <ArrowUpCircle className="w-5 h-5" />
                </button>
              )}
              {maySeeSensors && hasSensors && (
                <div className="relative" onMouseEnter={sensorsHover.enter} onMouseLeave={sensorsHover.leave}>
                  <button
                    onMouseEnter={sensorsHover.enter}
                    className={`p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors ${
                      showSensors ? 'text-bambu-green' : 'text-bambu-gray-light hover:text-white'
                    }`}
                    aria-label={t('settings.zigbee.sensors.title')} data-hint={t('settings.zigbee.sensors.title')}
                  >
                    <Thermometer className="w-5 h-5" />
                  </button>
                  {showSensors && (
          <SensorsPopover onClose={() => setShowSensors(false)} onPinnedChange={sensorsHover.setPinned} />
        )}
                </div>
              )}
              {hasSwitchbarPlugs && (
                <div className="relative" onMouseEnter={switchbarHover.enter} onMouseLeave={switchbarHover.leave}>
                  <button
                    onMouseEnter={switchbarHover.enter}
                    className={`p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors ${
                      showSwitchbar ? 'text-bambu-green' : 'text-bambu-gray-light hover:text-white'
                    }`}
                    aria-label={t('nav.smartSwitches', { defaultValue: 'Smart Switches' })} data-hint={t('nav.smartSwitches', { defaultValue: 'Smart Switches' })}
                  >
                    <Plug className="w-5 h-5" />
                  </button>
                  {showSwitchbar && (
                    <SwitchbarPopover onClose={() => setShowSwitchbar(false)} onPinnedChange={switchbarHover.setPinned} />
                  )}
                </div>
              )}
              {/* The rail keeps what acts now (owner, 2026-12-11): the update, the sensors, the plugs and
                  the logout. Install, links, shortcuts (the ? key still opens them), the theme and the
                  account menu (password, Connect slicer) wait in the open panel. */}
              {authEnabled && user && (
                <button
                  onClick={logout}
                  className="p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors text-bambu-gray-light hover:text-white"
                  aria-label={t('nav.logout', { defaultValue: 'Logout' })} data-hint={t('nav.logout', { defaultValue: 'Logout' })}
                >
                  <LogOut className="w-5 h-5" />
                </button>
              )}
            </div>
          )}
        </div>
      </aside>

      {/* Main content.
          ⚠️ No `overflow` here (WS-13 E7 G02): the window scrolls the page, and an overflow on
          <main> made it a scroll box that never scrolls — every `sticky` inside stuck to it,
          i.e. never. `min-w-0` keeps the flex item from growing past the screen instead. */}
      <main className={`flex-1 min-w-0 bg-bambu-dark transition-all duration-300 ${
        isSidebarCompact ? 'mt-14' : sidebarExpanded ? 'ml-64' : 'ml-16'
      }`}>
        {/* Debug logging indicator */}
        {debugLoggingState?.enabled && (
          <div className="bg-amber-100 dark:bg-amber-500/20 border-b border-amber-300 dark:border-amber-500/30 px-4 py-2 flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm">
              <Bug className="w-4 h-4 text-amber-500 animate-pulse" />
              <span className="text-amber-800 dark:text-amber-200">
                {t('support.debugLoggingActive', { defaultValue: 'Debug logging is active' })}
                {debugDuration !== null && (
                  <span className="text-amber-700/80 dark:text-amber-300/70 ml-2">
                    ({Math.floor(debugDuration / 60)}m {debugDuration % 60}s)
                  </span>
                )}
              </span>
              {/* A run started from the bug-report panel ends at that panel's
                  its Stop button, so send the user back there rather than to the
                  System page's raw toggle, which would drop the logs and the
                  description already written (upstream #2847). */}
              {bugReportLogging && (
                <button
                  onClick={() => setBugReportOpen(true)}
                  className="text-amber-700 dark:text-amber-400 hover:text-amber-900 dark:hover:text-amber-300 font-medium underline ml-2"
                >
                  {t('bugReport.resumeReport')}
                </button>
              )}
              <button
                onClick={() => navigate('/system')}
                className="text-amber-700 dark:text-amber-400 hover:text-amber-900 dark:hover:text-amber-300 font-medium underline ml-2"
              >
                {t('support.manageLogs', { defaultValue: 'Manage' })}
              </button>
            </div>
          </div>
        )}
        {devModeWarnings && devModeWarnings.length > 0 && (
          <div className="bg-orange-100 dark:bg-orange-500/20 border-b border-orange-300 dark:border-orange-500/30 px-4 py-2 flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm">
              <ShieldAlert className="w-4 h-4 text-orange-500" />
              <span className="text-orange-800 dark:text-orange-200">
                {t('printers.developerModeWarning', {
                  names: devModeWarnings.map(w => w.name).join(', '),
                  defaultValue: `Developer LAN mode is not enabled on: ${devModeWarnings.map(w => w.name).join(', ')}. Some features may not work.`
                })}
              </span>
              <a href="https://wiki.bambulab.com/en/knowledge-sharing/enable-developer-mode"
                 target="_blank" rel="noopener noreferrer"
                 className="text-orange-700 dark:text-orange-400 hover:text-orange-900 dark:hover:text-orange-300 font-medium underline ml-2">
                {t('printers.howToEnable', { defaultValue: 'How to enable' })}
              </a>
            </div>
          </div>
        )}
        {/* Persistent update banner */}
        {showUpdateBanner && (
          <div className="bg-bambu-green/20 border-b border-bambu-green/30 px-4 py-2 flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm">
              <ArrowUpCircle className="w-4 h-4 text-bambu-green" />
              <span>
                {t('nav.updateAvailableBanner', {
                  version: updateCheck?.latest_version,
                  defaultValue: `Version ${updateCheck?.latest_version} is available!`
                })}
              </span>
              <button
                onClick={() => navigate('/settings')}
                className="text-bambu-green hover:text-bambu-green/80 font-medium underline"
              >
                {t('nav.viewUpdate', { defaultValue: 'View update' })}
              </button>
            </div>
            <button
              onClick={dismissUpdateBanner}
              className="p-1 hover:bg-bambu-dark-tertiary rounded transition-colors"
              aria-label={t('common.dismiss', { defaultValue: 'Dismiss' })} data-hint={t('common.dismiss', { defaultValue: 'Dismiss' })}
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        )}
        <FarmStartupBanner />
        <Outlet />
      </main>

      <UnknownSpoolModal
        prompt={unknownSpool.prompt}
        isPending={unknownSpool.isPending}
        canLink={unknownSpool.canLink}
        canAdd={unknownSpool.canAdd}
        adding={unknownSpool.adding}
        onConfirm={unknownSpool.confirm}
        onLink={unknownSpool.link}
        onCancel={unknownSpool.cancel}
      />

      {/* Keyboard Shortcuts Modal */}
      {showShortcuts && (
        <KeyboardShortcutsModal
          onClose={() => setShowShortcuts(false)}
          sidebarItems={orderedSidebarIds.map(id => {
            if (isExternalLinkId(id)) {
              const extLink = extLinksMap.get(id);
              return extLink ? { type: 'external' as const, label: extLink.name } : null;
            } else {
              const navItem = navItemsMap.get(id);
              return navItem ? { type: 'nav' as const, label: navItem.labelKey, labelKey: navItem.labelKey } : null;
            }
          }).filter(Boolean) as { type: 'nav' | 'external'; label: string; labelKey?: string }[]}
        />
      )}

      {/* Plate Detection Alert Modal */}
      {plateDetectionAlert && (
        // The yellow accent border is this alert's whole point; an inline style
        // beats the shell's `border-bambu-dark-tertiary` whatever the emit order.
        <Modal
          onClose={() => setPlateDetectionAlert(null)}
          hideClose
          ariaLabel={t('plateAlert.title')}
          size="md"
          panelClassName="animate-in fade-in zoom-in duration-200"
          panelStyle={{ borderWidth: 2, borderColor: 'var(--color-yellow-500)' }}
        >
          <div className="p-4 text-center">
            <div className="w-16 h-16 mx-auto mb-4 rounded-full bg-yellow-500/20 flex items-center justify-center">
              <svg className="w-10 h-10 text-yellow-500" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
              </svg>
            </div>
            <h2 className="text-xl font-bold text-yellow-700 dark:text-yellow-400 mb-2">
              {t('plateAlert.title')}
            </h2>
            <p className="text-lg text-white mb-2">
              {plateDetectionAlert.printer_name}
            </p>
            <p className="text-bambu-gray mb-4">
              {t(plateDetectionAlert.reason === 'plate_check_unavailable' ? 'plateAlert.unavailableMessage' : 'plateAlert.message')}
            </p>
            <button
              onClick={() => setPlateDetectionAlert(null)}
              className="w-full py-3 px-4 bg-yellow-500 hover:bg-yellow-600 text-black font-semibold rounded-lg transition-colors"
            >
              {t('plateAlert.understand')}
            </button>
          </div>
        </Modal>
      )}

      {/* Change Password Modal */}
      {showChangePasswordModal && (
        <Modal
          onClose={() => {
            setShowChangePasswordModal(false);
            setChangePasswordData({ currentPassword: '', newPassword: '', confirmPassword: '' });
          }}
          title={t('changePassword.title')}
          icon={<Key className="w-5 h-5 text-bambu-green" />}
          size="md"
        >
          <CardContent>
            <div className="space-y-4">
              {/* Hidden username anchor so password-manager extensions (1Password,
                  Bitwarden, browser built-ins) key the Change Password flow to
                  the current user instead of hunting the DOM for a generic text
                  input (which used to latch onto the Printers-page search bar
                  and render it as a masked field — upstream #597d961b). */}
              <input
                type="text"
                name="username"
                autoComplete="username"
                value={user?.username ?? ''}
                readOnly
                hidden
                aria-hidden="true"
                tabIndex={-1}
              />
              {/* No rules on the current password: they describe the NEW one,
                  and an account created before they existed is still valid. */}
              <PasswordField
                label={t('changePassword.currentPassword')}
                value={changePasswordData.currentPassword}
                onChange={(currentPassword) => setChangePasswordData({ ...changePasswordData, currentPassword })}
                placeholder={t('changePassword.currentPasswordPlaceholder')}
                autoComplete="current-password"
              />
              <PasswordField
                label={t('changePassword.newPassword')}
                value={changePasswordData.newPassword}
                onChange={(newPassword) => setChangePasswordData({ ...changePasswordData, newPassword })}
                placeholder={t('changePassword.newPasswordPlaceholder')}
                showRules
              />
              <PasswordField
                label={t('changePassword.confirmPassword')}
                value={changePasswordData.confirmPassword}
                onChange={(confirmPassword) => setChangePasswordData({ ...changePasswordData, confirmPassword })}
                placeholder={t('changePassword.confirmPasswordPlaceholder')}
                mustMatch={changePasswordData.newPassword}
              />
            </div>
            <div className="mt-4 flex justify-end gap-3">
              <Button
                variant="secondary"
                onClick={() => {
                  setShowChangePasswordModal(false);
                  setChangePasswordData({ currentPassword: '', newPassword: '', confirmPassword: '' });
                }}
              >
                {t('common.cancel')}
              </Button>
              <Button
                onClick={async () => {
                  if (changePasswordData.newPassword !== changePasswordData.confirmPassword) {
                    showToast(t('changePassword.passwordsDoNotMatch'), 'error');
                    return;
                  }
                  const ruleKey = checkPasswordComplexity(changePasswordData.newPassword);
                  if (ruleKey) {
                    showToast(t(ruleKey), 'error');
                    return;
                  }
                  setChangePasswordLoading(true);
                  try {
                    await api.changePassword(changePasswordData.currentPassword, changePasswordData.newPassword);
                    showToast(t('changePassword.success'), 'success');
                    setShowChangePasswordModal(false);
                    setChangePasswordData({ currentPassword: '', newPassword: '', confirmPassword: '' });
                  } catch (error: unknown) {
                    const message = error instanceof Error ? error.message : t('changePassword.failed');
                    showToast(message, 'error');
                  } finally {
                    setChangePasswordLoading(false);
                  }
                }}
                disabled={changePasswordLoading || !changePasswordData.currentPassword || !changePasswordData.newPassword || changePasswordData.newPassword !== changePasswordData.confirmPassword || !isPasswordValid(changePasswordData.newPassword)}
              >
                {changePasswordLoading ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" />
                    {t('changePassword.changing')}
                  </>
                ) : (
                  <>
                    <Key className="w-4 h-4" />
                    {t('changePassword.title')}
                  </>
                )}
              </Button>
            </div>
          </CardContent>
        </Modal>
      )}

      {/* ⚠️ The panel always mounts HERE, at the Layout root. It must not move
          into the header alongside its compact-layout trigger: the header is
          `fixed z-40` and so its own stacking context, which would cap the
          panel at the header's level whatever its own z-index says. At the
          Layout root it sits at `z-[49]`, one below the modal layer
          (z = 50 + stack position) — above the header, and never over a dialog
          it would be inert under. */}
      <BugReportBubble
        showTrigger={!isSidebarCompact}
        open={bugReportOpen}
        onOpenChange={setBugReportOpen}
        onLoggingChange={setBugReportLogging}
      />
    </div>
    </EmbeddedCameraProvider>
  );
}
