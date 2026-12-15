import { useQuery, useQueries, useMutation, useQueryClient } from '@tanstack/react-query';
import { NumberInput } from '../components/NumberInput';
import { Loader2, Archive, MapPin, Plus, Plug, AlertTriangle, RotateCcw, Bell, Download, RefreshCw, ExternalLink, Globe, Droplets, Thermometer, FileText, Edit2, Send, CheckCircle, XCircle, History, Trash2, Zap, TrendingUp, Calendar, DollarSign, Power, PowerOff, Key, Copy, Database, X, Shield, Printer, Cylinder, Wifi, Home, Video, Users, Lock, ChevronDown, Save, Mail, Flame, Code, Pencil, ScanEye, Sparkles, MonitorPlay, Tag, Clock, ListOrdered, Lightbulb } from 'lucide-react';
import { availableEngines, hasEngineChoice, resolveEngine, type SliceEngineId } from '../lib/sliceEngines';
import { useTranslation } from 'react-i18next';
import { useNavigate, useSearchParams } from 'react-router';
import { api, macrosApi } from '../api/client';
import { invalidatePrinterFleet } from '../utils/printerFleetInvalidation';
import { cameraTestMessage } from '../utils/cameraTestMessage';
import type { ModelDispatchOrder, SecretAction } from '../api/client';
import { SecretInput } from '../components/SecretInput';
import { credentialDraft } from '../utils/credentialDraft';
import { checkPasswordComplexity, isPasswordValid } from '../utils/password';
import { useAuth } from '../contexts/AuthContext';
import { formatDateOnly, type DateFormat } from '../utils/date';
import { getCurrencySymbol, SUPPORTED_CURRENCIES } from '../utils/currency';
import type { AppSettings, AppSettingsUpdate, APIKey, CameraLightPolicy, SmartPlug, SmartPlugStatus, NotificationProvider, NotificationTemplate, UpdateStatus, GitBackupStatus, CloudAuthStatus, UserCreate, UserUpdate, UserResponse, StorageUsageResponse, Macro, MacroCreate, MacroUpdate, ZigbeeDevice } from '../api/client';
import { Card, CardContent, CardHeader } from '../components/Card';
import { WLEDSettings } from '../components/WLEDSettings';
import { LoadingBlock } from '../components/LoadingBlock';
import { LicencesModal } from '../components/LicencesModal';
import { CopyButton } from '../components/CopyButton';
import { Button } from '../components/Button';
import { Select } from '../components/Select';
import { UsbCameraDevicePicker } from '../components/UsbCameraDevicePicker';
import { Modal } from '../components/Modal';
import { LdapUserPicker } from '../components/LdapUserPicker';
import { ZigbeeCoordinatorCard } from '../components/zigbee/ZigbeeCoordinatorCard';
import { DryingSchedulesCard } from '../components/settings/DryingSchedulesCard';
import { DocumentSupplierCard } from '../components/settings/DocumentSupplierCard';
import { McpSettingsCard } from '../components/settings/McpSettingsCard';
import { SensorsSection } from '../components/zigbee/SensorsSection';
import { SmartPlugCard } from '../components/SmartPlugCard';
import { AddSmartPlugModal } from '../components/AddSmartPlugModal';
import { NotificationProviderCard } from '../components/NotificationProviderCard';
import { AddNotificationModal } from '../components/AddNotificationModal';
import { NotificationTemplateEditor } from '../components/NotificationTemplateEditor';
import { NotificationLogViewer } from '../components/NotificationLogViewer';
import { ConfirmModal } from '../components/ConfirmModal';
import { GcodeEditor } from '../components/GcodeEditor';
import { CreateUserAdvancedAuthModal } from '../components/CreateUserAdvancedAuthModal';
import { PasswordField } from '../components/PasswordField';
import { SubmitBlockedHint } from '../components/SubmitBlockedHint';
import CameraTokensPanel from '../components/settings/CameraTokensPanel';
import { CredentialRolloutNotice, RetiredCredentialNotice } from '../components/settings/CredentialRolloutNotice';
import { StandaloneCamerasPanel } from '../components/settings/StandaloneCamerasPanel';
import { StreamOverlayBuilder } from '../components/StreamOverlayBuilder';
import { SpoolmanSettings } from '../components/SpoolmanSettings';
import { KotushkinSettings } from '../components/KotushkinSettings';
import { SpoolDisplayNameSettings } from '../components/SpoolDisplayNameSettings';
import { SpoolSortOrderSettings } from '../components/SpoolSortOrderSettings';
import { ArchiveCleanupSettingsBlock } from '../components/ArchiveCleanupSettingsBlock';
import { LastNextRunCards } from '../components/LastNextRunCards';
import { SpoolCatalogSettings } from '../components/SpoolCatalogSettings';
import { ColorCatalogSettings } from '../components/ColorCatalogSettings';
import { ExternalLinksSettings } from '../components/ExternalLinksSettings';
import { VirtualPrinterList } from '../components/VirtualPrinterList';
import { GitBackupSettings } from '../components/GitBackupSettings';
import { EmailSettings } from '../components/EmailSettings';
import { LDAPSettings } from '../components/LDAPSettings';
import { TwoFactorSettings } from '../components/TwoFactorSettings';
import { OIDCProviderSettings } from '../components/OIDCProviderSettings';
import { PrinterAccessSettings } from '../components/PrinterAccessSettings';
import { SecurityStatusCard } from '../components/SecurityStatusCard';
import { SlicerPipelinesPanel } from '../components/SlicerPipelinesPanel';
import { FailureDetectionSettings } from '../components/FailureDetectionSettings';
import { ManyfoldConnectionCard } from '../components/ManyfoldConnectionCard';
import { APIBrowser } from '../components/APIBrowser';
import { Toggle } from '../components/Toggle';
import { getGroupName, getGroupDescription } from '../utils/groupI18n';
import { virtualPrinterApi } from '../api/client';
import { defaultNavItems, getDefaultView, setDefaultView } from '../components/Layout';
import { availableLanguages } from '../i18n';
import { useToast } from '../contexts/ToastContext';
import { useTheme, type ThemeStyle, type DarkBackground, type LightBackground, type ThemeAccent } from '../contexts/ThemeContext';
import { useState, useEffect, useId, useRef, useCallback, useMemo } from 'react';
import { Palette, Search, Settings } from 'lucide-react';
import { registerSettingsSearch, getSettingsSearchEntries } from '../lib/settingsSearch';
import { mcpKeyPreset } from '../lib/mcpKeyPreset';
import { ADMIN_SETTING_FIELDS } from '../lib/adminSettings';
import { SlicerHealthIndicator } from '../components/SlicerHealthIndicator';
import { PrintOptionsPreferencesPanel } from '../components/settings/PrintOptionsPreferencesPanel';
import { ArchivedPrintersPanel } from '../components/settings/ArchivedPrintersPanel';
import { LabelDevicesSettings } from '../components/settings/LabelDevicesSettings';
import { StaggerGroupPickers } from '../components/settings/StaggerGroupPickers';
import { LabelTemplateEditor } from '../components/labels/LabelTemplateEditor';
import { LabelSheetEditor } from '../components/labels/LabelSheetEditor';
import { RetentionCard } from '../components/settings/RetentionCard';
import { PrinterLocationsCard } from '../components/settings/PrinterLocationsCard';
import { PrinterTagsCard } from '../components/settings/PrinterTagsCard';
import { CloudLinkSettings } from '../components/settings/CloudLinkSettings';
import { PreheatFilamentTargetsEditor } from '../components/PreheatFilamentTargetsEditor';
import { StepPreviewUpdateNote } from '../components/StepPreviewUpdateNote';
import { adoptUntouchedServerChanges } from '../utils/settingsReconcile';
import { invalidateOrderViews, invalidateQueueViews } from '../utils/queryInvalidation';
import { summarizePlugEnergy } from '../utils/plugEnergySummary';

const validTabs = ['general', 'slicing', 'printing', 'camera', 'filament', 'notifications', 'plugs', 'network', 'wled', 'virtual-printer', 'apikeys', 'failure-detection', 'users', 'backup'] as const;
type TabType = typeof validTabs[number];
type UsersSubTab = 'users' | 'email' | 'ldap' | 'twofa' | 'oidc' | 'security' | 'printer-access';
/** ⚠️ Everything about labels lives under `marking` — the designs AND the
 *  printers that put them on stock. Splitting the two put half the answer
 *  under Printing, beside bed levelling, which is not the question anybody
 *  has when they are looking for it. */
type FilamentSubTab = 'general' | 'marking';

// The server's rule for a price sensor (schemas/settings.py ENERGY_PRICE_ENTITY_PATTERN, never empty here).
const PRICE_ENTITY_PATTERN = /^(sensor|input_number|number)\.[a-z0-9_]+$/;

/** The cards of the Camera tab that an address can name (`#card-…`). */
const CAMERA_CARD_IDS = ['card-camera', 'card-camera-tokens', 'card-stream-overlay'];

// Module-level search registry. Tab-level entries only — see lib/settingsSearch.ts
// for the design note. Adding a narrower `anchor="card-xyz"` entry + id on the
// target Card is the upgrade path when keyword searches miss something.
registerSettingsSearch({ labelKey: 'settings.tabs.general', tab: 'general', keywords: 'general language date time format printer model cards appearance theme dark light archive auto save thumbnails currency cost kwh price file manager disk updates version firmware beta sidebar links navigation dispatch note supplier requisites iban documents', anchor: 'tab-general' });
registerSettingsSearch({ labelKey: 'settings.tabs.slicing', tab: 'slicing', keywords: 'slicing slicer sidecar orcaslicer bambu studio url api preset profile slice engine open desktop stall timeout', anchor: 'tab-slicing' });
registerSettingsSearch({ labelKey: 'settings.preferredSlicer', tab: 'slicing', keywords: 'preferred slicer orcaslicer bambu studio desktop open in slicer slice engine', anchor: 'card-slicer-configuration' });
registerSettingsSearch({ labelKey: 'settings.useSlicerApi', tab: 'slicing', keywords: 'server side slicing sidecar api url health timeout orcaslicer bambu studio', anchor: 'card-slicer-configuration' });
registerSettingsSearch({ labelKey: 'settings.pipelines.title', tab: 'slicing', keywords: 'saved slice settings pipeline preset printer process filament bed', anchor: 'card-slicer-pipelines' });
registerSettingsSearch({ labelKey: 'settings.tabs.printing', tab: 'printing', keywords: 'printing bed leveling flow calibration vibration first layer timelapse staggered batch delay start group plate clear confirm auto queue printer order any model print hours idle priority gcode injection farmloop swapmod autoclear drying presets temperature humidity ams ftp retry upload eta forecast file transfer allowance', anchor: 'tab-printing' });
registerSettingsSearch({ labelKey: 'printOptionsPrefs.cardTitle', labelFallback: 'Saved Print Profiles', tab: 'printing', keywords: 'print options profile preferences saved per user model toggles bed leveling flow timelapse mesh swap macros copy', anchor: 'card-print-options-prefs' });
registerSettingsSearch({ labelKey: 'labelEditor.title', tab: 'filament', subTab: 'marking', keywords: 'label template design editor sticker niimbot barcode qr code placeholder print printer bridge cassette', anchor: 'card-label-designs' });
registerSettingsSearch({ labelKey: 'labelSheets.title', tab: 'filament', subTab: 'marking', keywords: 'sheet sheets avery paper page grid columns rows margin gap label stickers a4 a5 letter', anchor: 'card-label-sheets' });
registerSettingsSearch({ labelKey: 'settings.tabs.filament', tab: 'filament', keywords: 'filament checks warning runout remaining print modal custom mapping ams thresholds humidity temperature history retention spoolman tracking inventory sync remote integration spool catalog color catalog brand material import export', anchor: 'tab-filament' });
registerSettingsSearch({ labelKey: 'settings.tabs.notifications', tab: 'notifications', keywords: 'notifications providers telegram discord email webhook ntfy pushover home assistant message templates notification text edit digest log viewer', anchor: 'tab-notifications' });
registerSettingsSearch({ labelKey: 'settings.tabs.smartPlugs', tab: 'plugs', keywords: 'smart plugs sensors датчики Zigbee Home Assistant storage температура вологість energy power automation tapo kasa tplink shelly tasmota discovery kwh monitoring', anchor: 'tab-plugs' });
registerSettingsSearch({ labelKey: 'settings.tabs.network', tab: 'network', keywords: 'network external url reverse proxy public notification link ftp retry upload retries backoff home assistant ha hass mqtt publishing broker topic integration prometheus metrics grafana monitoring bearer token', anchor: 'tab-network' });
registerSettingsSearch({ labelKey: 'settings.tabs.cloudLink', tab: 'network', keywords: 'cloud link portal remote pairing publish', anchor: 'card-cloud-link' });
registerSettingsSearch({ labelKey: 'settings.tabs.virtualPrinter', tab: 'virtual-printer', keywords: 'virtual printer proxy archive slicer bambustudio orcaslicer ip bind port', anchor: 'tab-virtual-printer' });
registerSettingsSearch({ labelKey: 'settings.tabs.apiKeys', tab: 'apikeys', keywords: 'api keys create permission scope webhook endpoint post http browser documentation test token bearer', anchor: 'tab-apikeys' });
registerSettingsSearch({ labelKey: 'settings.mcp.title', tab: 'apikeys', keywords: 'mcp ai assistant codex claude chatgpt skill plugin', anchor: 'card-mcp' });
registerSettingsSearch({ labelKey: 'settings.tabs.camera', tab: 'camera', keywords: 'camera cameras view mode window overlay embedded chamber light external video stream rtsp mjpeg usb snapshot rotation other standalone room', anchor: 'card-camera' });
registerSettingsSearch({ labelKey: 'cameraTokens.title', tab: 'camera', keywords: 'camera token long-lived home assistant frigate kiosk stream bblt cam wall status monitor tv', anchor: 'card-camera-tokens' });
registerSettingsSearch({ labelKey: 'streamOverlay.builder.title', labelFallback: 'Streaming Overlay', tab: 'camera', keywords: 'streaming overlay obs browser source stream url token logo', anchor: 'card-stream-overlay' });
registerSettingsSearch({ labelKey: 'settings.tabs.failureDetection', labelFallback: 'Failure Detection', tab: 'failure-detection', keywords: 'failure detection ai ml obico octoeverywhere spaghetti detect monitoring', anchor: 'card-fd-ml' });
registerSettingsSearch({ labelKey: 'failureDetection.perPrinterTitle', labelFallback: 'Per-Printer Settings', tab: 'failure-detection', keywords: 'failure detection per printer enable per-printer sensitivity', anchor: 'card-fd-perprinter' });
registerSettingsSearch({ labelKey: 'failureDetection.statusTitle', labelFallback: 'Detection Status', tab: 'failure-detection', keywords: 'failure detection status running connection', anchor: 'card-fd-status' });
registerSettingsSearch({ labelKey: 'failureDetection.historyTitle', labelFallback: 'Detection History', tab: 'failure-detection', keywords: 'failure detection history log events', anchor: 'card-fd-history' });
registerSettingsSearch({ labelKey: 'settings.tabs.users', tab: 'users', subTab: 'users', keywords: 'users accounts list groups roles permissions administrators operators viewers current user profile password change', anchor: 'tab-users-users' });
registerSettingsSearch({ labelKey: 'settings.sessionPolicy.title', labelFallback: 'Session Policy', tab: 'users', subTab: 'users', keywords: 'session timeout expiry logout remember me jwt token lifetime', anchor: 'card-session-policy' });
registerSettingsSearch({ labelKey: 'settings.email.smtpSettings', labelFallback: 'SMTP Configuration', tab: 'users', subTab: 'email', keywords: 'smtp email send server port password auth starttls ssl', anchor: 'tab-users-email' });
registerSettingsSearch({ labelKey: 'settings.ldap.title', labelFallback: 'LDAP Authentication', tab: 'users', subTab: 'ldap', keywords: 'ldap active directory ad authentication bind dn search base group mapping', anchor: 'tab-users-ldap' });
registerSettingsSearch({ labelKey: 'settings.printerAccess.title', labelFallback: 'Printer access', tab: 'users', subTab: 'printer-access', keywords: 'printer access limit group team printers locations who has access restrict', anchor: 'tab-users-printer-access' });
registerSettingsSearch({ labelKey: 'settings.tabs.backup', tab: 'backup', keywords: 'backup github gitlab restore download cloud sync profiles archives schedule', anchor: 'tab-backup' });

const STORAGE_CATEGORY_COLORS: Record<string, string> = {
  database: 'bg-blue-600',
  library_files: 'bg-green-500',
  library_thumbnails: 'bg-teal-500',
  library_other: 'bg-emerald-700',
  archive_timelapses: 'bg-red-500',
  archive_thumbnails: 'bg-amber-500',
  archive_files: 'bg-sky-500',
  virtual_printer_uploads: 'bg-purple-500',
  virtual_printer_upload_cache: 'bg-fuchsia-500',
  virtual_printer_certs: 'bg-violet-500',
  virtual_printer_other: 'bg-purple-700',
  downloads: 'bg-cyan-500',
  attachments: 'bg-rose-500',
  part_renders: 'bg-indigo-500',
  obico_detections: 'bg-amber-600',
  plate_calibration: 'bg-lime-500',
  logs: 'bg-orange-500',
  other_data: 'bg-yellow-500',
};

const STORAGE_FALLBACK_COLORS = [
  'bg-blue-500',
  'bg-green-500',
  'bg-yellow-500',
  'bg-red-500',
  'bg-orange-500',
  'bg-teal-500',
  'bg-cyan-500',
  'bg-purple-500',
];

const getStorageColor = (key: string, index: number) =>
  STORAGE_CATEGORY_COLORS[key] || STORAGE_FALLBACK_COLORS[index % STORAGE_FALLBACK_COLORS.length];

// Maps internal tab id to the actual i18n key under `settings.tabs.*`.
// BamDude uses camelCase keys in locales (smartPlugs / apiKeys / virtualPrinter)
// while the internal tab ids use kebab / shortened forms.
const TAB_I18N_KEY: Record<TabType, string> = {
  general: 'general',
  slicing: 'slicing',
  printing: 'printing',
  camera: 'camera',
  filament: 'filament',
  notifications: 'notifications',
  plugs: 'smartPlugs',
  network: 'network',
  wled: 'wled',
  'virtual-printer': 'virtualPrinter',
  apikeys: 'apiKeys',
  'failure-detection': 'failureDetection',
  users: 'users',
  backup: 'backup',
};

interface SettingsSearchBarProps {
  onSelect: (entry: ReturnType<typeof getSettingsSearchEntries>[number]) => void;
}

function SettingsSearchBar({ onSelect }: SettingsSearchBarProps) {
  const { t } = useTranslation();
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  // WLED (N02) is a printers:update tab: it is not searchable without that right.
  const { hasPermission, loading: authLoading } = useAuth();
  const canManageWled = !authLoading && hasPermission('printers:update');
  const allEntries = useMemo(
    () => getSettingsSearchEntries().filter((entry) => entry.tab !== 'wled' || canManageWled),
    [canManageWled],
  );

  const labelFor = useCallback(
    (entry: ReturnType<typeof getSettingsSearchEntries>[number]) => {
      const translated = t(entry.labelKey, { defaultValue: '' });
      return translated || entry.labelFallback || entry.labelKey;
    },
    [t]
  );

  const results = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return [];
    return allEntries
      .filter((e) => {
        const label = labelFor(e).toLowerCase();
        return label.includes(q) || e.keywords.toLowerCase().includes(q);
      })
      .slice(0, 12);
  }, [query, allEntries, labelFor]);

  useEffect(() => {
    const onClickOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onClickOutside);
    return () => document.removeEventListener('mousedown', onClickOutside);
  }, []);

  return (
    <div ref={containerRef} className="relative w-full sm:w-72">
      <div className="relative">
        <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray" />
        <input
          type="text"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          placeholder={t('settings.search.placeholder')}
          className="w-full bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg pl-9 pr-3 py-2 text-sm text-white placeholder-bambu-gray focus:outline-none focus:border-bambu-green"
        />
      </div>
      {open && query.trim() && (
        <div className="absolute right-0 mt-1 w-full sm:w-80 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-lg max-h-80 overflow-y-auto z-20">
          {results.length === 0 ? (
            <div className="px-3 py-2 text-sm text-bambu-gray">{t('settings.search.noResults')}</div>
          ) : (
            results.map((entry) => (
              <button
                key={entry.anchor}
                type="button"
                onClick={() => {
                  onSelect(entry);
                  setQuery('');
                  setOpen(false);
                }}
                className="w-full text-left px-3 py-2 text-sm text-white hover:bg-bambu-dark-tertiary"
              >
                <div className="font-medium">{labelFor(entry)}</div>
                <div className="text-xs text-bambu-gray truncate">
                  {t(`settings.tabs.${TAB_I18N_KEY[entry.tab]}`, { defaultValue: entry.tab })}
                  {entry.subTab ? ` › ${entry.subTab}` : ''}
                </div>
              </button>
            ))
          )}
        </div>
      )}
    </div>
  );
}

export function SettingsPage() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { t, i18n } = useTranslation();
  const { showToast } = useToast();
  const { authEnabled, user, isAdmin, hasPermission, loading: authLoading } = useAuth();
  // WLED (N02, upstream #3124): a printers:update tab.
  const canManageWled = !authLoading && hasPermission('printers:update');
  const {
    mode, resolvedMode,
    darkStyle, darkBackground, darkAccent,
    lightStyle, lightBackground, lightAccent,
    progressInTitle, tabDisplay,
    setMode,
    setDarkStyle, setDarkBackground, setDarkAccent,
    setLightStyle, setLightBackground, setLightAccent,
    setProgressInTitle, setTabDisplay,
  } = useTheme();
  const releaseNotesHeadingId = useId();
  const macroHeadingId = useId();
  const [localSettings, setLocalSettings] = useState<AppSettings | null>(null);
  // Moves when the streaming-overlay builder created a token, so the token
  // list above it reads the tokens again.
  const [overlayTokensCreated, setOverlayTokensCreated] = useState(0);
  const [secretActions, setSecretActions] = useState<Record<string, SecretAction>>({});
  // Transient typed strings for the per-filament humidity threshold inputs
  // (#1605). Committed back to localSettings.ams_humidity_thresholds on blur so
  // intermediate values ("", "3", "5") aren't eaten by the [5, 95] clamp mid-type.
  const [humidityDrafts, setHumidityDrafts] = useState<Record<string, string>>({});
  // The same treatment for the sustained-humidity minutes: clamped to 5..240
  // when the field is left, so "2" on the way to "25" is not rewritten mid-type.
  const [sustainedDraft, setSustainedDraft] = useState<string | null>(null);
  const [showPlugModal, setShowPlugModal] = useState(false);
  // Which paired device the operator pressed "add" on in the coordinator
  // card. The sensors section owns the dialog it opens; this only carries
  // the choice between two components that do not know about each other.
  const [adoptSensorDevice, setAdoptSensorDevice] = useState<ZigbeeDevice | null>(null);
  const [editingPlug, setEditingPlug] = useState<SmartPlug | null>(null);
  const [showNotificationModal, setShowNotificationModal] = useState(false);
  const [editingProvider, setEditingProvider] = useState<NotificationProvider | null>(null);
  const [editingTemplate, setEditingTemplate] = useState<NotificationTemplate | null>(null);
  const [showLogViewer, setShowLogViewer] = useState(false);
  const [notifSubTab, setNotifSubTab] = useState<'providers' | 'templates'>('providers');
  const [defaultView, setDefaultViewState] = useState<string>(getDefaultView());

  // Initialize tab from URL params (handle legacy ?tab=email → users tab + email sub-tab)
  const tabParam = searchParams.get('tab');
  const isLegacyEmailTab = tabParam === 'email';
  // The camera cards used to sit under Printing and API Keys. An address that
  // names one of them by its id opens the Camera tab, whatever tab it says.
  const linksToCameraCard = CAMERA_CARD_IDS.includes(window.location.hash.slice(1));
  const initialTab = isLegacyEmailTab ? 'users' : linksToCameraCard ? 'camera' : (tabParam && validTabs.includes(tabParam as TabType) ? tabParam as TabType : 'general');
  const [activeTab, setActiveTab] = useState<TabType>(initialTab);
  // N62: ``?tab=users&sub=printer-access&printer=<id>`` — a printer card's "Who has access" opens here.
  const accessPrinterParam = Number(searchParams.get('printer'));
  const accessPrinterId = searchParams.get('sub') === 'printer-access' && accessPrinterParam > 0 ? accessPrinterParam : null;
  const [usersSubTab, setUsersSubTab] = useState<UsersSubTab>(
    isLegacyEmailTab ? 'email' : tabParam === 'users' && searchParams.get('sub') === 'printer-access' ? 'printer-access' : 'users',
  );
  const [filamentSubTab, setFilamentSubTab] = useState<FilamentSubTab>('general');

  // Update URL when tab changes
  const handleTabChange = (tab: TabType) => {
    setActiveTab(tab);
    if (tab === 'users') {
      setUsersSubTab('users');
    }
    if (tab === 'general') {
      searchParams.delete('tab');
    } else {
      searchParams.set('tab', tab);
    }
    setSearchParams(searchParams, { replace: true });
  };

  // A WLED tab the reader may not use (a deep link, or the right revoked meanwhile) goes back to General.
  useEffect(() => {
    if (!authLoading && activeTab === 'wled' && !canManageWled) handleTabChange('general');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authLoading, activeTab, canManageWled]);

  // The card an address or a pointer asked for, scrolled to once it is drawn
  // (the tab renders only after the settings arrive).
  const [pendingCard, setPendingCard] = useState<string | null>(linksToCameraCard ? window.location.hash.slice(1) : null);
  const openCameraCard = (cardId: string) => {
    handleTabChange('camera');
    setPendingCard(cardId);
  };
  useEffect(() => {
    if (!pendingCard || activeTab !== 'camera') return;
    const card = document.getElementById(pendingCard);
    if (!card) return; // not drawn yet: the settings are still loading
    card.scrollIntoView?.({ block: 'start' });
    setPendingCard(null);
  }, [pendingCard, activeTab, localSettings]);
  const [showCreateAPIKey, setShowCreateAPIKey] = useState(false);
  const [newAPIKeyName, setNewAPIKeyName] = useState('');
  const [newAPIKeyPermissions, setNewAPIKeyPermissions] = useState({
    can_queue: true,
    can_control_printer: false,
    can_read_status: true,
    can_access_cloud: false,
    can_access_mcp: false,
    can_read_mcp_logs: false,
    can_read_mcp_personal: false,
    can_manage_library: true,
    can_manage_inventory: true,
    can_manage_maintenance: true,
    can_manage_archives: true,
    can_manage_projects: true,
    // Off by default, unlike every scope above. Those split capabilities keys
    // already had; this one is new, and it is what a desktop bridge sitting on
    // somebody's machine authenticates with — granting it must be deliberate.
    can_print_labels: false,
    // Narrow opt-ins, off by default: the electricity-price door for Home Assistant, and messages to
    // the farm as an external app. Neither is a general settings or notifications right.
    can_update_energy_cost: false,
    can_send_notifications: false,
  });
  const [createdAPIKey, setCreatedAPIKey] = useState<string | null>(null);
  const [showDeleteAPIKeyConfirm, setShowDeleteAPIKeyConfirm] = useState<number | null>(null);
  const [testApiKey, setTestApiKey] = useState('');

  // Confirm modal states
  const [showClearLogsConfirm, setShowClearLogsConfirm] = useState(false);
  const [showClearStorageConfirm, setShowClearStorageConfirm] = useState(false);
  const [showBulkPlugConfirm, setShowBulkPlugConfirm] = useState<'on' | 'off' | null>(null);
  const [showReleaseNotes, setShowReleaseNotes] = useState(false);
  const [showLicences, setShowLicences] = useState(false);
  const [showChangePasswordModal, setShowChangePasswordModal] = useState(false);
  const [changePasswordData, setChangePasswordData] = useState({ currentPassword: '', newPassword: '', confirmPassword: '' });
  const [changePasswordLoading, setChangePasswordLoading] = useState(false);
  const [storageUsageRefreshing, setStorageUsageRefreshing] = useState(false);

  // User management state
  const [showCreateUserModal, setShowCreateUserModal] = useState(false);
  // Tab toggle inside the create-user modal: Local form vs LDAP picker
  // (upstream Bambuddy #1298). Resets whenever the modal is opened so a
  // previously-active LDAP tab doesn't surprise the admin on next open.
  const [createUserAuthSource, setCreateUserAuthSource] = useState<'local' | 'ldap'>('local');
  const [showEditUserModal, setShowEditUserModal] = useState(false);
  const [editingUserId, setEditingUserId] = useState<number | null>(null);
  const [deleteUserId, setDeleteUserId] = useState<number | null>(null);
  const [deleteUserItemCounts, setDeleteUserItemCounts] = useState<{ archives: number; queue_items: number; library_files: number; auto_queue_items: number } | null>(null);
  const [deleteUserLoading, setDeleteUserLoading] = useState(false);
  const [userFormData, setUserFormData] = useState<{
    username: string;
    password?: string;
    email?: string;
    confirmPassword: string;
    role: string;
    group_ids: number[];
  }>({
    username: '',
    password: '',
    email: '',
    confirmPassword: '',
    role: 'user',
    group_ids: [],
  });

  // Group management state
  const [deleteGroupId, setDeleteGroupId] = useState<number | null>(null);

  // Home Assistant test connection state
  const [haTestResult, setHaTestResult] = useState<{ success: boolean; message: string | null; reason?: string | null; error: string | null } | null>(null);
  const [haTestLoading, setHaTestLoading] = useState(false);

  // External camera test state
  const [extCameraTestResults, setExtCameraTestResults] = useState<Record<number, { success: boolean; error?: string; resolution?: string } | null>>({});
  const [extCameraTestLoading, setExtCameraTestLoading] = useState<Record<number, boolean>>({});

  // Macro management state
  const [showMacroModal, setShowMacroModal] = useState(false);
  const [editingMacro, setEditingMacro] = useState<Macro | null>(null);
  const [macroForm, setMacroForm] = useState<MacroCreate>({
    name: '',
    description: null,
    printer_models: ['*'],
    swap_mode_only: false,
    swap_profile: null,
    event: 'swap_mode_start',
    action_type: 'gcode',
    mqtt_action: null,
    mqtt_action_param: null,
    trigger_layer: null,
    delay_seconds: 0,
    gcode: '',
    enabled: true,
  });
  const [deleteMacroId, setDeleteMacroId] = useState<number | null>(null);

  const handleDefaultViewChange = (path: string) => {
    setDefaultViewState(path);
    setDefaultView(path);
    showToast(t('settings.toast.settingsSaved'), 'success');
  };

  const handleResetSidebarOrder = () => {
    localStorage.removeItem('sidebarOrder');
    window.location.reload();
  };

  const isDefaultSidebarEnabled = !!localSettings?.default_sidebar_order;

  const handleToggleDefaultSidebarOrder = async (enabled: boolean) => {
    try {
      if (enabled) {
        let orderArr: string[];
        const stored = localStorage.getItem('sidebarOrder');
        try {
          orderArr = stored ? JSON.parse(stored) : defaultNavItems.map(i => i.id);
        } catch {
          orderArr = defaultNavItems.map(i => i.id);
        }
        if (!Array.isArray(orderArr) || orderArr.length === 0) {
          orderArr = defaultNavItems.map(i => i.id);
        }
        const payload = JSON.stringify({ order: orderArr });
        await api.updateSettings({ default_sidebar_order: payload });
        setLocalSettings(prev => prev ? { ...prev, default_sidebar_order: payload } : prev);
        showToast(t('settings.sidebarDefaultSet'), 'success');
      } else {
        await api.updateSettings({ default_sidebar_order: '' });
        setLocalSettings(prev => prev ? { ...prev, default_sidebar_order: '' } : prev);
        showToast(t('settings.sidebarDefaultCleared'), 'success');
      }
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      queryClient.invalidateQueries({ queryKey: ['default-sidebar-order'] });
    } catch {
      showToast(t('settings.sidebarDefaultFailed'), 'error');
    }
  };

  const { data: settings, isLoading } = useQuery({
    queryKey: ['settings'],
    queryFn: api.getSettings,
  });

  // Only used to hide SQLite-specific actions (VACUUM) when the deployment
  // runs on PostgreSQL. Cached for the session - the engine doesn't change
  // at runtime.
  const { data: systemInfo } = useQuery({
    queryKey: ['system-info'],
    queryFn: api.getSystemInfo,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const dbIsSqlite = systemInfo?.database.engine !== 'PostgreSQL';

  const {
    data: storageUsage,
    isLoading: storageUsageLoading,
    isFetching: storageUsageFetching,
  } = useQuery<StorageUsageResponse>({
    queryKey: ['storage-usage'],
    queryFn: () => api.getStorageUsage(),
    enabled: activeTab === 'general',
    staleTime: Infinity,
    refetchInterval: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  const handleStorageUsageRefresh = async () => {
    setStorageUsageRefreshing(true);
    try {
      const data = await api.getStorageUsage({ refresh: true });
      queryClient.setQueryData(['storage-usage'], data);
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Failed to refresh storage usage';
      showToast(message, 'error');
    } finally {
      setStorageUsageRefreshing(false);
    }
  };

  const { data: smartPlugs, isLoading: plugsLoading } = useQuery({
    queryKey: ['smart-plugs'],
    queryFn: api.getSmartPlugs,
  });

  // Fetch energy data for all smart plugs when on the plugs tab
  const { data: plugEnergySummary, isLoading: energyLoading } = useQuery({
    queryKey: ['smart-plugs-energy', smartPlugs?.map(p => p.id)],
    queryFn: async () => {
      if (!smartPlugs || smartPlugs.length === 0) return null;
      const statuses = await Promise.all(
        smartPlugs.filter(p => p.enabled).map(async (plug) => {
          try {
            const status = await api.getSmartPlugStatus(plug.id);
            return { plug, status };
          } catch {
            return { plug, status: null as SmartPlugStatus | null };
          }
        })
      );

      // Online = answers; energy is summed from those that meter (upstream #2859).
      return {
        ...summarizePlugEnergy(statuses),
        totalPlugs: smartPlugs.filter(p => p.enabled).length,
      };
    },
    enabled: activeTab === 'plugs' && !!smartPlugs && smartPlugs.length > 0,
    refetchInterval: activeTab === 'plugs' ? 10000 : false, // Refresh every 10s when on plugs tab
  });

  const { data: notificationProviders, isLoading: providersLoading } = useQuery({
    queryKey: ['notification-providers'],
    queryFn: api.getNotificationProviders,
  });

  const { data: apiKeys, isLoading: apiKeysLoading } = useQuery({
    queryKey: ['api-keys'],
    queryFn: api.getAPIKeys,
  });

  const createAPIKeyMutation = useMutation({
    mutationFn: (data: {
      name: string;
      can_queue: boolean;
      can_control_printer: boolean;
      can_read_status: boolean;
      can_access_cloud: boolean;
      can_access_mcp: boolean;
      can_read_mcp_logs: boolean;
      can_read_mcp_personal: boolean;
      can_manage_library: boolean;
      can_manage_inventory: boolean;
      can_manage_maintenance: boolean;
      can_manage_archives: boolean;
      can_manage_projects: boolean;
      can_print_labels: boolean;
      can_update_energy_cost: boolean;
      can_send_notifications: boolean;
    }) => api.createAPIKey(data),
    onSuccess: (data) => {
      setCreatedAPIKey(data.key || null);
      setShowCreateAPIKey(false);
      setNewAPIKeyName('');
      queryClient.invalidateQueries({ queryKey: ['api-keys'] });
      showToast(t('settings.toast.apiKeyCreated'));
    },
    onError: (error: Error) => {
      showToast(`Failed to create API key: ${error.message}`, 'error');
    },
  });

  const deleteAPIKeyMutation = useMutation({
    mutationFn: (id: number) => api.deleteAPIKey(id),
    onSuccess: (_data, deletedId) => {
      // Synchronously filter out the deleted key from the React Query
      // cache so the row disappears immediately instead of waiting on the
      // refetch fired by `invalidateQueries`. The server already confirmed
      // the delete, so the cache is the source of truth here.
      queryClient.setQueryData<APIKey[]>(['api-keys'], (old) =>
        (old ?? []).filter((key) => key.id !== deletedId)
      );
      showToast(t('settings.toast.apiKeyDeleted'));
    },
    onError: (error: Error) => {
      showToast(`Failed to delete API key: ${error.message}`, 'error');
    },
  });

  // Macros
  const { data: macros } = useQuery({
    queryKey: ['macros'],
    queryFn: macrosApi.getMacros,
    enabled: activeTab === 'printing',
  });

  const { data: macroMeta } = useQuery({
    queryKey: ['macroMeta'],
    queryFn: macrosApi.getMacroMeta,
    enabled: activeTab === 'printing',
  });

  const createMacroMutation = useMutation({
    mutationFn: (data: MacroCreate) => macrosApi.createMacro(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['macros'] });
      setShowMacroModal(false);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const updateMacroMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: MacroUpdate }) => macrosApi.updateMacro(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['macros'] });
      setShowMacroModal(false);
      setEditingMacro(null);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const deleteMacroMutation = useMutation({
    mutationFn: (id: number) => macrosApi.deleteMacro(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['macros'] });
      setDeleteMacroId(null);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const handleOpenAddMacro = () => {
    setEditingMacro(null);
    setMacroForm({
      name: '',
      description: null,
      printer_models: ['*'],
      swap_mode_only: false,
      swap_profile: null,
      event: 'swap_mode_start',
      action_type: 'gcode',
      mqtt_action: null,
      mqtt_action_param: null,
      trigger_layer: null,
      delay_seconds: 0,
      gcode: '',
      enabled: true,
    });
    setShowMacroModal(true);
  };

  const handleOpenEditMacro = (macro: Macro) => {
    setEditingMacro(macro);
    setMacroForm({
      name: macro.name,
      description: macro.description,
      printer_models: macro.printer_models,
      swap_mode_only: macro.swap_mode_only,
      swap_profile: macro.swap_profile,
      event: macro.event,
      action_type: macro.action_type,
      mqtt_action: macro.mqtt_action,
      mqtt_action_param: macro.mqtt_action_param,
      trigger_layer: macro.trigger_layer,
      delay_seconds: macro.delay_seconds,
      gcode: macro.gcode,
      enabled: macro.enabled,
    });
    setShowMacroModal(true);
  };

  const handleSaveMacro = () => {
    if (editingMacro) {
      updateMacroMutation.mutate({ id: editingMacro.id, data: macroForm });
    } else {
      createMacroMutation.mutate(macroForm);
    }
  };

  const { data: printers } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  const { data: notificationTemplates, isLoading: templatesLoading } = useQuery({
    queryKey: ['notification-templates'],
    queryFn: api.getNotificationTemplates,
  });

  // Virtual printer status for tab indicator
  const { data: virtualPrinterSettings } = useQuery({
    queryKey: ['virtual-printer-settings'],
    queryFn: virtualPrinterApi.getSettings,
    refetchInterval: 10000,
  });
  const virtualPrinterRunning = virtualPrinterSettings?.status?.running ?? false;

  const { data: ffmpegStatus } = useQuery({
    queryKey: ['ffmpeg-status'],
    queryFn: api.checkFfmpeg,
  });

  const { data: versionInfo } = useQuery({
    queryKey: ['version'],
    queryFn: api.getVersion,
  });

  const { data: updateCheck, refetch: refetchUpdateCheck, isRefetching: isCheckingUpdate } = useQuery({
    queryKey: ['updateCheck'],
    queryFn: api.checkForUpdates,
    enabled: settings?.check_updates !== false,
    staleTime: 5 * 60 * 1000,
  });

  const { data: updateStatus, refetch: refetchUpdateStatus } = useQuery({
    queryKey: ['updateStatus'],
    queryFn: api.getUpdateStatus,
    refetchInterval: (query) => {
      const status = query.state.data as UpdateStatus | undefined;
      // Poll while update is in progress
      if (status?.status === 'downloading' || status?.status === 'installing') {
        return 1000;
      }
      return false;
    },
  });

  // MQTT status for Network tab
  const { data: mqttStatus } = useQuery({
    queryKey: ['mqtt-status'],
    queryFn: api.getMQTTStatus,
    refetchInterval: activeTab === 'network' ? 5000 : false, // Poll every 5s when on Network tab
  });

  // Git backup status for Backup tab indicator
  const { data: gitBackupStatus } = useQuery<GitBackupStatus>({
    queryKey: ['git-backup-status'],
    queryFn: api.getGitBackupStatus,
    enabled: isAdmin && hasPermission('git:backup'),
  });

  // Cloud auth status for Backup tab indicator
  const { data: cloudAuthStatus } = useQuery<CloudAuthStatus>({
    queryKey: ['cloud-status'],
    queryFn: api.getCloudStatus,
  });

  // Obico AI failure detection status for the Failure Detection tab indicator (#172)
  const { data: obicoStatus } = useQuery({
    queryKey: ['obico-status'],
    queryFn: api.getObicoStatus,
  });
  const { data: octoEverywhereStatus } = useQuery({
    queryKey: ['octoeverywhere-status'],
    queryFn: api.getOctoEverywhereStatus,
  });
  const obicoActive = !!(obicoStatus?.is_running && obicoStatus?.enabled)
    || !!(octoEverywhereStatus?.is_running && octoEverywhereStatus?.enabled && octoEverywhereStatus?.api_key_configured);

  // Advanced auth status for user creation
  const { data: advancedAuthStatus = { advanced_auth_enabled: false, smtp_configured: false, local_login_enabled: true, autologin_provider_id: null } } = useQuery({
    queryKey: ['advancedAuthStatus'],
    queryFn: () => api.getAdvancedAuthStatus(),
  });

  const { data: ldapStatus } = useQuery({
    queryKey: ['ldapStatus'],
    queryFn: () => api.getLDAPStatus(),
  });

  // Library trash settings (#1008). Separate endpoint from the generic
  // /settings — persists retention window + auto-purge config. Admin-only.
  const canPurge = hasPermission('library:purge');
  const { data: trashSettings } = useQuery({
    queryKey: ['library-trash-settings'],
    queryFn: () => api.getLibraryTrashSettings(),
    enabled: canPurge,
  });
  // Last-run / next-run telemetry for the auto-purge cards.
  const { data: libraryAutoPurgeStatus } = useQuery({
    queryKey: ['library-auto-purge-status'],
    queryFn: () => api.getLibraryAutoPurgeStatus(),
    enabled: canPurge,
    refetchInterval: 60_000,
  });

  const updateTrashSettingsMutation = useMutation({
    mutationFn: (body: {
      retention_days: number;
      auto_purge_enabled: boolean;
      auto_purge_days: number;
      auto_purge_include_never_printed: boolean;
    }) => api.updateLibraryTrashSettings(body),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['library-trash-settings'] });
      // Toggling auto-mode flips the next_run_at calculation, so refresh
      // the cards alongside the settings.
      queryClient.invalidateQueries({ queryKey: ['library-auto-purge-status'] });
      showToast(t('settings.toast.settingsSaved'));
    },
    onError: (e: Error) => showToast(e.message || t('libraryAutoPurge.saveFailed'), 'error'),
  });

  const saveTrashSettings = (patch: Partial<{
    retention_days: number;
    auto_purge_enabled: boolean;
    auto_purge_days: number;
    auto_purge_include_never_printed: boolean;
  }>) => {
    if (!trashSettings) return;
    updateTrashSettingsMutation.mutate({
      retention_days: trashSettings.retention_days,
      auto_purge_enabled: trashSettings.auto_purge_enabled,
      auto_purge_days: trashSettings.auto_purge_days,
      auto_purge_include_never_printed: trashSettings.auto_purge_include_never_printed,
      ...patch,
    });
  };

  // Archive trash retention (#1008 follow-up).
  const canPurgeArchives = hasPermission('archives:purge');
  const { data: archiveTrashSettings } = useQuery({
    queryKey: ['archive-trash-settings'],
    queryFn: () => api.getArchiveTrashSettings(),
    enabled: canPurgeArchives,
  });

  const updateArchiveTrashSettingsMutation = useMutation({
    mutationFn: (body: { retention_days: number }) => api.updateArchiveTrashSettings(body),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['archive-trash-settings'] });
      showToast(t('settings.toast.settingsSaved'));
    },
    onError: (e: Error) => showToast(e.message || t('archiveAutoPurge.saveFailed'), 'error'),
  });

  // User management queries and mutations
  const { data: usersData = [], isLoading: usersLoading } = useQuery({
    queryKey: ['users'],
    queryFn: () => api.getUsers(),
    enabled: authEnabled && hasPermission('users:read'),
  });

  const { data: groupsData = [], isLoading: groupsLoading } = useQuery({
    queryKey: ['groups'],
    queryFn: () => api.getGroups(),
    enabled: authEnabled && hasPermission('groups:read'),
  });

  const createUserMutation = useMutation({
    mutationFn: (data: UserCreate) => api.createUser(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['users'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      setShowCreateUserModal(false);
      setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
      showToast(t('settings.toast.userCreated'));
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const updateUserMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: UserUpdate }) => api.updateUser(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['users'] });
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      setShowEditUserModal(false);
      setEditingUserId(null);
      setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
      showToast(t('settings.toast.userUpdated'));
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const deleteUserMutation = useMutation({
    mutationFn: ({ id, deleteItems }: { id: number; deleteItems: boolean }) => api.deleteUser(id, deleteItems),
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['users'] });
      showToast(result?.affected_orders.length
        ? t('settings.toast.userDeletedOrderWork', { orders: result.affected_orders.map(order => order.name).join(', ') })
        : t('settings.toast.userDeleted'));
      setDeleteUserId(null);
      setDeleteUserItemCounts(null);
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  const resetPasswordMutation = useMutation({
    mutationFn: (userId: number) => api.resetUserPassword({ user_id: userId }),
    onSuccess: (response) => {
      showToast(response.message, 'success');
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  // Function to initiate user deletion with item count check
  const handleDeleteUserClick = async (userId: number) => {
    setDeleteUserId(userId);
    setDeleteUserLoading(true);
    try {
      const counts = await api.getUserItemsCount(userId);
      setDeleteUserItemCounts(counts);
    } catch {
      // If we can't get counts, just proceed without showing item options
      setDeleteUserItemCounts({ archives: 0, queue_items: 0, library_files: 0, auto_queue_items: 0 });
    } finally {
      setDeleteUserLoading(false);
    }
  };

  const deleteGroupMutation = useMutation({
    mutationFn: (id: number) => api.deleteGroup(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['groups'] });
      showToast(t('settings.toast.groupDeleted'));
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  // User management handlers
  const handleCreateUser = () => {
    // Use the status from the query hook
    const advancedAuthEnabled = advancedAuthStatus?.advanced_auth_enabled || false;

    if (!userFormData.username) {
      showToast(t('settings.toast.fillRequiredFields'), 'error');
      return;
    }

    // Email is required when advanced auth is enabled
    if (advancedAuthEnabled && !userFormData.email) {
      showToast('Email is required when advanced authentication is enabled', 'error');
      return;
    }

    // Password validation only when advanced auth is disabled
    if (!advancedAuthEnabled) {
      if (!userFormData.password) {
        showToast(t('settings.toast.fillRequiredFields'), 'error');
        return;
      }
      if (userFormData.password !== userFormData.confirmPassword) {
        showToast(t('settings.toast.passwordsDoNotMatch'), 'error');
        return;
      }
      const passwordError = checkPasswordComplexity(userFormData.password);
      if (passwordError) {
        showToast(t(passwordError), 'error');
        return;
      }
    }

    createUserMutation.mutate({
      username: userFormData.username,
      password: advancedAuthEnabled ? undefined : userFormData.password,
      email: userFormData.email || undefined,
      role: userFormData.role,
      group_ids: userFormData.group_ids.length > 0 ? userFormData.group_ids : undefined,
    });
  };

  const handleUpdateUser = (id: number) => {
    if (userFormData.password) {
      if (userFormData.password !== userFormData.confirmPassword) {
        showToast(t('settings.toast.passwordsDoNotMatch'), 'error');
        return;
      }
      const passwordError = checkPasswordComplexity(userFormData.password);
      if (passwordError) {
        showToast(t(passwordError), 'error');
        return;
      }
    }
    const updateData: UserUpdate = {
      username: userFormData.username || undefined,
      password: userFormData.password || undefined,
      email: userFormData.email || undefined,
      role: userFormData.role,
      group_ids: userFormData.group_ids,
    };
    if (!updateData.password) {
      delete updateData.password;
    }
    updateUserMutation.mutate({ id, data: updateData });
  };

  const startEditUser = (userToEdit: UserResponse) => {
    setEditingUserId(userToEdit.id);
    setUserFormData({
      username: userToEdit.username,
      password: '',
      email: userToEdit.email || '',
      confirmPassword: '',
      role: userToEdit.role,
      group_ids: userToEdit.groups?.map(g => g.id) || [],
    });
    setShowEditUserModal(true);
  };

  const toggleUserGroup = (groupId: number) => {
    setUserFormData(prev => ({
      ...prev,
      group_ids: prev.group_ids.includes(groupId)
        ? prev.group_ids.filter(id => id !== groupId)
        : [...prev.group_ids, groupId],
    }));
  };

  const applyUpdateMutation = useMutation({
    // Pass the tag from the latest /check so apply hits exactly the release
    // the user just saw (handles beta vs stable channel correctly — pre-fix
    // the backend hardcoded origin/main and silently no-op'd beta installs).
    mutationFn: (tagName?: string) => api.applyUpdate(tagName),
    onSuccess: (data) => {
      // Both HA-addon and plain Docker return a managed-deployment message
      // instead of starting an in-place upgrade — surface as a toast so the
      // operator sees the actual instructions (HA: go to Supervisor; Docker:
      // run the compose snippet).
      if (data.is_ha_addon || data.is_docker || data.is_windows_installer) {
        showToast(data.message, 'error');
      } else {
        refetchUpdateStatus();
      }
    },
  });

  // Test all notification providers
  const [testAllResult, setTestAllResult] = useState<{
    tested: number;
    success: number;
    failed: number;
    results: Array<{
      provider_id: number;
      provider_name: string;
      provider_type: string;
      success: boolean;
      message: string;
    }>;
  } | null>(null);

  const testAllMutation = useMutation({
    mutationFn: api.testAllNotificationProviders,
    onSuccess: (data) => {
      setTestAllResult(data);
      queryClient.invalidateQueries({ queryKey: ['notification-providers'] });
      if (data.failed === 0) {
        showToast(`All ${data.tested} providers tested successfully!`, 'success');
      } else {
        showToast(`${data.success}/${data.tested} providers succeeded`, data.failed > 0 ? 'error' : 'success');
      }
    },
    onError: (error: Error) => {
      showToast(`Failed to test providers: ${error.message}`, 'error');
    },
  });

  // Bulk action for smart plugs
  const bulkPlugActionMutation = useMutation({
    mutationFn: async (action: 'on' | 'off') => {
      if (!smartPlugs) return { success: 0, failed: 0 };
      const enabledPlugs = smartPlugs.filter(p => p.enabled);
      const results = await Promise.all(
        enabledPlugs.map(async (plug) => {
          try {
            await api.controlSmartPlug(plug.id, action);
            return { success: true };
          } catch {
            return { success: false };
          }
        })
      );
      return {
        success: results.filter(r => r.success).length,
        failed: results.filter(r => !r.success).length,
      };
    },
    onSuccess: (data, action) => {
      queryClient.invalidateQueries({ queryKey: ['smart-plugs'] });
      queryClient.invalidateQueries({ queryKey: ['smart-plugs-energy'] });
      if (data.failed === 0) {
        showToast(`All ${data.success} plugs turned ${action}`, 'success');
      } else {
        showToast(`${data.success} plugs turned ${action}, ${data.failed} failed`, 'error');
      }
    },
    onError: (error: Error) => {
      showToast(`Failed: ${error.message}`, 'error');
    },
  });

  // Ref for debounce timeout
  const saveTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const isSavingRef = useRef(false);
  const isInitialLoadRef = useRef(true);

  // #2716: the last server snapshot this page reconciled with. It is what makes
  // "did the user edit this field?" a well-defined question — a field where
  // localSettings still equals the baseline has not been touched since that
  // reconcile, so a newer server value can be adopted instead of the page's
  // stale copy being written back over it.
  //
  // Before this, the debounced save diffed against the LIVE ['settings'] cache,
  // which made a value changed on the server — another tab, another admin, a
  // backup restore, our own log-retention writer, a refetch driven by any of the
  // other observers of that key — indistinguishable from a local edit. The page
  // then reverted it a few hundred ms later. No interaction was required: the
  // query carries a 60 s staleTime and refetchOnWindowFocus, so returning to the
  // tab was enough.
  const serverBaselineRef = useRef<typeof settings | null>(null);

  // Sync local state when settings load
  useEffect(() => {
    if (settings && !localSettings) {
      // Auto-detect external_url from browser if not set
      const settingsWithExternalUrl = {
        ...settings,
        external_url: settings.external_url || (isAdmin ? window.location.origin : settings.external_url),
      };
      // The baseline is the RAW server row, not this adjusted copy: a detected
      // external_url has to read as a local change so it still gets persisted.
      serverBaselineRef.current = settings;
      setLocalSettings(settingsWithExternalUrl);
      // Mark initial load complete after a short delay
      setTimeout(() => {
        isInitialLoadRef.current = false;
      }, 100);
    }
  }, [settings, localSettings, isAdmin]);

  // #2716: reconcile a moved server snapshot into the local copy. A field the
  // user has not touched since the last reconcile takes the server's value; a
  // field they have edited keeps theirs and is saved over it by the debounced
  // effect below — so the newer of the two writes wins either way, instead of
  // the page always winning. Declared before that effect so the baseline has
  // already moved by the time it computes its diff in the same commit.
  useEffect(() => {
    const baseline = serverBaselineRef.current;
    if (!settings || !localSettings || !baseline || settings === baseline) {
      return;
    }
    const adopted = adoptUntouchedServerChanges(baseline, localSettings, settings);
    serverBaselineRef.current = settings;
    if (Object.keys(adopted).length > 0) {
      setLocalSettings(prev => (prev ? { ...prev, ...adopted } : prev));
    }
  }, [settings, localSettings]);

  // The compose directory the update commands are prefixed with: the operator's
  // saved value first, the container's guess only as a fallback. ⚠️ Never the
  // other way round — clearing the field has to mean "use the guess", not
  // "resurrect what I just cleared".
  const composeDir = (settings?.docker_compose_dir || updateCheck?.compose_dir_detected || '').trim();
  // ⚠️ Double-quoted, because a path can contain spaces. The backend refuses a
  // trailing backslash for exactly this reason — it would escape the closing
  // quote and swallow the rest of the line.
  const composeCdPrefix = composeDir ? `cd "${composeDir}" && ` : '';
  const [composeDirInput, setComposeDirInput] = useState('');
  useEffect(() => {
    setComposeDirInput(settings?.docker_compose_dir ?? '');
  }, [settings?.docker_compose_dir]);

  const updateMutation = useMutation({
    mutationFn: api.updateSettings,
    onSuccess: (data) => {
      const previous = serverBaselineRef.current;
      if (previous && (
        previous.forecast_operator_absence_enabled !== data.forecast_operator_absence_enabled ||
        previous.forecast_operator_absence_start !== data.forecast_operator_absence_start ||
        previous.forecast_operator_absence_end !== data.forecast_operator_absence_end ||
        previous.forecast_operator_timezone !== data.forecast_operator_timezone
      )) {
        // The calendar changes both fleet recipe selection and its ETA. Mark
        // inactive order/queue views stale too, so returning needs no reload.
        invalidateOrderViews(queryClient);
        invalidateQueueViews(queryClient);
      }
      // #2716: the row we just saved becomes the snapshot to diff against. The
      // setQueryData below would normally let the reconcile effect do this, but
      // only if react-query hands back a new object — setting it here means the
      // baseline never lags behind a save regardless.
      serverBaselineRef.current = data;
      queryClient.setQueryData(['settings'], data);
      // The curated copy every non-settings page renders with (dates, times, currency).
      queryClient.invalidateQueries({ queryKey: ['ui-preferences'] });
      // Don't call setLocalSettings(data) here - it would overwrite in-progress
      // user input (e.g. typing a hostname) with the stale saved snapshot,
      // causing the text field to reset mid-typing. Instead, let the useEffect
      // re-compare the updated `settings` with current `localSettings` and
      // debounce-save any remaining differences.
      queryClient.invalidateQueries({ queryKey: ['archiveStats'] });
      // Toggling archive_3mf_retention_enabled / changing days flips the
      // server-side next_run_at calculation in /archives/cleanup/status, but
      // that query polls on its own 60s interval — without this nudge the
      // Last/Next run cards stay frozen on the pre-toggle snapshot for up to
      // a minute after the user enables auto-mode.
      queryClient.invalidateQueries({ queryKey: ['archive-cleanup-status'] });
      queryClient.invalidateQueries({ queryKey: ['archive-cleanup-preview'] });
      // The filament rate prices a product's estimate (WS-13 E1 CL4) — every product's.
      queryClient.invalidateQueries({ queryKey: ['product-estimate'] });
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(`Failed to save: ${error.message}`, 'error');
      // Choosing a price sensor makes the server ask Home Assistant before it saves. A save that
      // failed leaves the page's copy different from the server's, and the debounced effect
      // would send it again — and ask Home Assistant again — for as long as it fails. Put the
      // source back to what the server holds; the draft stays in its fields for another try.
      const baseline = serverBaselineRef.current;
      if (baseline) {
        setLocalSettings(prev => prev && (
          (prev.energy_price_source ?? 'fixed') !== (baseline.energy_price_source ?? 'fixed') ||
          (prev.energy_price_ha_entity ?? '') !== (baseline.energy_price_ha_entity ?? '')
        ) ? {
          ...prev,
          energy_price_source: baseline.energy_price_source ?? 'fixed',
          energy_price_ha_entity: baseline.energy_price_ha_entity ?? '',
        } : prev);
      }
    },
    onSettled: () => {
      // Reset saving flag when mutation completes (success or error)
      isSavingRef.current = false;
    },
  });

  // Which printers have a light BamDude can switch. One batched read into the
  // same ['printerStatus', id] cache the cards and the wall keep; no polling.
  const printerStatusQueries = useQueries({
    queries: (printers ?? []).map((p) => ({
      queryKey: ['printerStatus', p.id],
      queryFn: () => api.getPrinterStatus(p.id),
      staleTime: 30_000,
      enabled: activeTab === 'camera',
    })),
  });
  // The farm toggle is the master switch: off, and nothing per printer is
  // shown (nor acted on — the backend reads it the same way).
  const cameraLightSelectable = (printerId: number): boolean => {
    if (!localSettings?.camera_light_auto) return false;
    const index = (printers ?? []).findIndex((p) => p.id === printerId);
    const status = index >= 0 ? printerStatusQueries[index]?.data : undefined;
    return !(status?.connected && status.has_chamber_light === false);
  };

  const usbCameras = useQuery({
    queryKey: ['usb-cameras'],
    queryFn: ({ signal }) => api.getUsbCameras(signal),
    enabled: activeTab === 'camera' && hasPermission('printers:update') &&
      !!printers?.some((printer) => printer.external_camera_enabled && printer.external_camera_type === 'usb'),
    staleTime: 30_000,
    retry: false,
  });

  const updatePrinterMutation = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<{ secret_actions: Partial<Record<'external_camera_url' | 'external_camera_snapshot_url', 'keep' | 'clear' | 'replace'>>; external_camera_url: string | null; external_camera_type: string | null; external_camera_enabled: boolean; external_camera_snapshot_url: string | null; camera_rotation: number; camera_light_auto: CameraLightPolicy }> }) =>
      api.updatePrinter(id, data),
    onSuccess: (_, { data }) => {
      void invalidatePrinterFleet(queryClient);
      if ('external_camera_url' in data || 'external_camera_enabled' in data || 'external_camera_type' in data) {
        void queryClient.invalidateQueries({ queryKey: ['usb-cameras'] });
      }
      showToast(t('settings.toast.cameraSettingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(`Failed to update printer: ${error.message}`, 'error');
    },
  });

  // Debounced auto-save when localSettings change
  useEffect(() => {
    // Skip if initial load or no settings
    const baseline = serverBaselineRef.current;
    if (isInitialLoadRef.current || !localSettings || !settings || !baseline) {
      return;
    }

    // Safety net: skip auto-save entirely when the user lacks settings:update.
    // The actual user feedback (toast + revert) lives in updateSetting below,
    // which runs once per click. Doing it here as well would fire on every
    // React render since the debounced-save effect depends on non-stable refs.
    if (!hasPermission('settings:update')) {
      return;
    }

    // Check if there are actual changes
    const hasChanges =
      baseline.capture_finish_photo !== localSettings.capture_finish_photo ||
      (baseline.camera_light_auto ?? false) !== (localSettings.camera_light_auto ?? false) ||
      (baseline.camera_light_auto_obico ?? false) !== (localSettings.camera_light_auto_obico ?? false) ||
      // ⚠️ Every setting must be listed here or it silently never saves: this
      // is a hand-maintained comparison, and a field missing from it leaves the
      // toggle moving on screen while the debounced save is never triggered.
      // Adding a setting means touching THREE places — the schema, the save
      // payload below, and this list.
      (baseline.delete_timelapse_after_attach ?? false) !== (localSettings.delete_timelapse_after_attach ?? false) ||
      (baseline.archive_3mf_retention_enabled ?? false) !== (localSettings.archive_3mf_retention_enabled ?? false) ||
      (baseline.archive_3mf_retention_days ?? 30) !== (localSettings.archive_3mf_retention_days ?? 30) ||
      baseline.default_filament_cost !== localSettings.default_filament_cost ||
      baseline.currency !== localSettings.currency ||
      (baseline.document_supplier_name ?? '') !== (localSettings.document_supplier_name ?? '') ||
      (baseline.document_supplier_address ?? '') !== (localSettings.document_supplier_address ?? '') ||
      (baseline.document_supplier_phone ?? '') !== (localSettings.document_supplier_phone ?? '') ||
      (baseline.document_supplier_code ?? '') !== (localSettings.document_supplier_code ?? '') ||
      (baseline.document_supplier_iban ?? '') !== (localSettings.document_supplier_iban ?? '') ||
      baseline.energy_cost_per_kwh !== localSettings.energy_cost_per_kwh ||
      (baseline.energy_price_source ?? 'fixed') !== (localSettings.energy_price_source ?? 'fixed') ||
      (baseline.energy_price_ha_entity ?? '') !== (localSettings.energy_price_ha_entity ?? '') ||
      baseline.check_updates !== localSettings.check_updates ||
      (baseline.check_printer_firmware ?? true) !== (localSettings.check_printer_firmware ?? true) ||
      (baseline.include_beta_updates ?? false) !== (localSettings.include_beta_updates ?? false) ||
      (baseline.local_login_enabled ?? true) !== (localSettings.local_login_enabled ?? true) ||
      (baseline.telemetry_enabled ?? true) !== (localSettings.telemetry_enabled ?? true) ||
      (baseline.bed_cooled_threshold ?? 35) !== (localSettings.bed_cooled_threshold ?? 35) ||
      (baseline.pause_warning_minutes ?? 5) !== (localSettings.pause_warning_minutes ?? 5) ||
      (baseline.outcome_reminder_after_minutes ?? 60) !== (localSettings.outcome_reminder_after_minutes ?? 60) ||
      (baseline.plug_stall_reminder_hours ?? 24) !== (localSettings.plug_stall_reminder_hours ?? 24) ||
      baseline.ams_humidity_good !== localSettings.ams_humidity_good ||
      baseline.ams_humidity_fair !== localSettings.ams_humidity_fair ||
      baseline.ams_temp_good !== localSettings.ams_temp_good ||
      baseline.ams_temp_fair !== localSettings.ams_temp_fair ||
      (baseline.ams_temp_alarm ?? null) !== (localSettings.ams_temp_alarm ?? null) ||
      baseline.ams_history_retention_days !== localSettings.ams_history_retention_days ||
      // Nullish-fallback so a transient ``undefined`` on either side
      // (stale settings query mid-fetch, fresh install before any
      // user write) doesn't trigger an infinite save loop. Mirrors the
      // ``archive_3mf_retention_days`` pattern above.
      (baseline.log_retention_days ?? 7) !== (localSettings.log_retention_days ?? 7) ||
      (baseline.slow_query_ms ?? 0) !== (localSettings.slow_query_ms ?? 0) ||
      (baseline.slow_request_ms ?? 0) !== (localSettings.slow_request_ms ?? 0) ||
      baseline.disable_filament_warnings !== localSettings.disable_filament_warnings ||
      (baseline.prefer_lowest_filament ?? true) !== (localSettings.prefer_lowest_filament ?? true) ||
      (baseline.runout_zero_point_enabled ?? true) !== (localSettings.runout_zero_point_enabled ?? true) ||
      (baseline.runout_archive_spool_enabled ?? false) !== (localSettings.runout_archive_spool_enabled ?? false) ||
      (baseline.ams_sync_bidirectional ?? true) !== (localSettings.ams_sync_bidirectional ?? true) ||
      (baseline.runout_purge_grams ?? 0) !== (localSettings.runout_purge_grams ?? 0) ||
      (baseline.usage_events_retention_hours ?? 72) !== (localSettings.usage_events_retention_hours ?? 72) ||
      (baseline.queue_drying_enabled ?? false) !== (localSettings.queue_drying_enabled ?? false) ||
      (baseline.queue_shortest_first ?? false) !== (localSettings.queue_shortest_first ?? false) ||
      (baseline.auto_queue_rebalance_models ?? false) !== (localSettings.auto_queue_rebalance_models ?? false) ||
      (baseline.auto_queue_compatible_models ?? false) !== (localSettings.auto_queue_compatible_models ?? false) ||
      (baseline.auto_queue_return_failed ?? false) !== (localSettings.auto_queue_return_failed ?? false) ||
      (baseline.model_dispatch_order ?? 'fewest_hours') !== (localSettings.model_dispatch_order ?? 'fewest_hours') ||
      (baseline.auto_order_for_batches ?? false) !== (localSettings.auto_order_for_batches ?? false) ||
      (baseline.default_force_color_match ?? false) !== (localSettings.default_force_color_match ?? false) ||
      (baseline.queue_drying_block ?? false) !== (localSettings.queue_drying_block ?? false) ||
      (baseline.ambient_drying_enabled ?? false) !== (localSettings.ambient_drying_enabled ?? false) ||
      (baseline.print_drying_enabled ?? false) !== (localSettings.print_drying_enabled ?? false) ||
      (baseline.auto_drying_sustained_minutes ?? 15) !== (localSettings.auto_drying_sustained_minutes ?? 15) ||
      (baseline.drying_presets ?? '') !== (localSettings.drying_presets ?? '') ||
      (baseline.ams_humidity_thresholds ?? '') !== (localSettings.ams_humidity_thresholds ?? '') ||
      (baseline.stagger_enabled ?? false) !== (localSettings.stagger_enabled ?? false) ||
      (baseline.stagger_concurrent ?? 2) !== (localSettings.stagger_concurrent ?? 2) ||
      (baseline.stagger_interval_minutes ?? 5) !== (localSettings.stagger_interval_minutes ?? 5) ||
      (baseline.stagger_wait_for_bed ?? true) !== (localSettings.stagger_wait_for_bed ?? true) ||
      (baseline.stagger_strict_for_direct_dispatch ?? false) !== (localSettings.stagger_strict_for_direct_dispatch ?? false) ||
      (baseline.forecast_upload_seconds ?? 120) !== (localSettings.forecast_upload_seconds ?? 120) ||
      (baseline.forecast_plate_clear_minutes ?? 10) !== (localSettings.forecast_plate_clear_minutes ?? 10) ||
      (baseline.forecast_operator_absence_enabled ?? false) !== (localSettings.forecast_operator_absence_enabled ?? false) ||
      (baseline.forecast_operator_absence_start ?? '23:00') !== (localSettings.forecast_operator_absence_start ?? '23:00') ||
      (baseline.forecast_operator_absence_end ?? '08:00') !== (localSettings.forecast_operator_absence_end ?? '08:00') ||
      baseline.forecast_operator_timezone !== localSettings.forecast_operator_timezone ||
      (baseline.stagger_split_by_tags ?? false) !== (localSettings.stagger_split_by_tags ?? false) ||
      (baseline.stagger_group_tag_ids ?? '[]') !== (localSettings.stagger_group_tag_ids ?? '[]') ||
      (baseline.stagger_tag_limits ?? '{}') !== (localSettings.stagger_tag_limits ?? '{}') ||
      (baseline.stagger_split_by_location ?? false) !== (localSettings.stagger_split_by_location ?? false) ||
      (baseline.stagger_group_location_ids ?? '[]') !== (localSettings.stagger_group_location_ids ?? '[]') ||
      (baseline.stagger_location_limits ?? '{}') !== (localSettings.stagger_location_limits ?? '{}') ||
      (baseline.preheat_enabled ?? false) !== (localSettings.preheat_enabled ?? false) ||
      (baseline.preheat_filament_targets ?? '') !== (localSettings.preheat_filament_targets ?? '') ||
      (baseline.preheat_max_wait_seconds ?? 900) !== (localSettings.preheat_max_wait_seconds ?? 900) ||
      (baseline.preheat_soak_seconds ?? 300) !== (localSettings.preheat_soak_seconds ?? 300) ||
      baseline.per_printer_mapping_expanded !== localSettings.per_printer_mapping_expanded ||
      baseline.date_format !== localSettings.date_format ||
      baseline.time_format !== localSettings.time_format ||
      baseline.ftp_retry_enabled !== localSettings.ftp_retry_enabled ||
      baseline.ftp_retry_count !== localSettings.ftp_retry_count ||
      baseline.ftp_retry_delay !== localSettings.ftp_retry_delay ||
      baseline.ftp_timeout !== localSettings.ftp_timeout ||
      baseline.external_url !== localSettings.external_url ||
      baseline.ha_enabled !== localSettings.ha_enabled ||
      Number(baseline.library_disk_warning_gb ?? 5) !== Number(localSettings.library_disk_warning_gb ?? 5) ||
      (baseline.library_all_files_recursive ?? false) !== (localSettings.library_all_files_recursive ?? false) ||
      (baseline.camera_view_mode ?? 'window') !== (localSettings.camera_view_mode ?? 'window') ||
      resolveEngine(baseline.slice_engine) !== resolveEngine(localSettings.slice_engine) ||
      (baseline.preferred_slicer ?? 'bambu_studio') !== (localSettings.preferred_slicer ?? 'bambu_studio') ||
      (baseline.open_in_slicer ?? null) !== (localSettings.open_in_slicer ?? null) ||
      (baseline.use_slicer_api ?? false) !== (localSettings.use_slicer_api ?? false) ||
      (baseline.orcaslicer_api_url ?? '') !== (localSettings.orcaslicer_api_url ?? '') ||
      (baseline.bambu_studio_api_url ?? '') !== (localSettings.bambu_studio_api_url ?? '') ||
      (baseline.slicer_stall_timeout_minutes ?? 15) !== (localSettings.slicer_stall_timeout_minutes ?? 15) ||
      (baseline.session_max_hours ?? 720) !== (localSettings.session_max_hours ?? 720) ||
      (baseline.user_notifications_enabled ?? true) !== (localSettings.user_notifications_enabled ?? true);

    if (!hasChanges) {
      return;
    }
    // A demotion or server refresh can leave a restricted local draft behind;
    // it must not keep autosaving empty preference patches on every response.
    if (!isAdmin && !Object.entries(localSettings).some(([key, value]) =>
      !ADMIN_SETTING_FIELDS.has(key) && value !== baseline[key as keyof AppSettings])) return;


    // Don't queue more saves while one is in progress
    if (isSavingRef.current) {
      return;
    }

    // Clear existing timeout
    if (saveTimeoutRef.current) {
      clearTimeout(saveTimeoutRef.current);
    }

    // Set new debounced save (500ms delay)
    saveTimeoutRef.current = setTimeout(() => {
      // Skip if a save is already in progress
      if (isSavingRef.current) {
        return;
      }
      isSavingRef.current = true;
      // Only send the fields we manage on this page (exclude virtual_printer_* which are managed separately)
      const settingsToSave: AppSettingsUpdate = {
        capture_finish_photo: localSettings.capture_finish_photo,
        camera_light_auto: localSettings.camera_light_auto,
        camera_light_auto_obico: localSettings.camera_light_auto_obico,
        delete_timelapse_after_attach: localSettings.delete_timelapse_after_attach,
        archive_3mf_retention_enabled: localSettings.archive_3mf_retention_enabled,
        archive_3mf_retention_days: localSettings.archive_3mf_retention_days,
        default_filament_cost: localSettings.default_filament_cost,
        currency: localSettings.currency,
        document_supplier_name: localSettings.document_supplier_name,
        document_supplier_address: localSettings.document_supplier_address,
        document_supplier_phone: localSettings.document_supplier_phone,
        document_supplier_code: localSettings.document_supplier_code,
        document_supplier_iban: localSettings.document_supplier_iban,
        energy_cost_per_kwh: localSettings.energy_cost_per_kwh,
        energy_price_source: localSettings.energy_price_source ?? 'fixed',
        energy_price_ha_entity: localSettings.energy_price_ha_entity ?? '',
        check_updates: localSettings.check_updates,
        check_printer_firmware: localSettings.check_printer_firmware,
        include_beta_updates: localSettings.include_beta_updates,
        local_login_enabled: localSettings.local_login_enabled,
        telemetry_enabled: localSettings.telemetry_enabled,
        bed_cooled_threshold: localSettings.bed_cooled_threshold,
        pause_warning_minutes: localSettings.pause_warning_minutes,
        outcome_reminder_after_minutes: localSettings.outcome_reminder_after_minutes,
        plug_stall_reminder_hours: localSettings.plug_stall_reminder_hours,
        ams_humidity_good: localSettings.ams_humidity_good,
        ams_humidity_fair: localSettings.ams_humidity_fair,
        ams_temp_good: localSettings.ams_temp_good,
        ams_temp_fair: localSettings.ams_temp_fair,
        // An explicit null clears it — omitting the key would keep the old value.
        ams_temp_alarm: localSettings.ams_temp_alarm ?? null,
        ams_history_retention_days: localSettings.ams_history_retention_days,
        log_retention_days: localSettings.log_retention_days,
        slow_query_ms: localSettings.slow_query_ms,
        slow_request_ms: localSettings.slow_request_ms,
        disable_filament_warnings: localSettings.disable_filament_warnings,
        prefer_lowest_filament: localSettings.prefer_lowest_filament,
        runout_zero_point_enabled: localSettings.runout_zero_point_enabled,
        runout_archive_spool_enabled: localSettings.runout_archive_spool_enabled,
        ams_sync_bidirectional: localSettings.ams_sync_bidirectional,
        runout_purge_grams: localSettings.runout_purge_grams,
        usage_events_retention_hours: localSettings.usage_events_retention_hours,
        queue_drying_enabled: localSettings.queue_drying_enabled,
        queue_shortest_first: localSettings.queue_shortest_first,
        auto_queue_rebalance_models: localSettings.auto_queue_rebalance_models,
        auto_queue_compatible_models: localSettings.auto_queue_compatible_models,
        auto_queue_return_failed: localSettings.auto_queue_return_failed,
        model_dispatch_order: localSettings.model_dispatch_order,
        auto_order_for_batches: localSettings.auto_order_for_batches,
        default_force_color_match: localSettings.default_force_color_match,
        queue_drying_block: localSettings.queue_drying_block,
        ambient_drying_enabled: localSettings.ambient_drying_enabled,
        print_drying_enabled: localSettings.print_drying_enabled,
        auto_drying_sustained_minutes: localSettings.auto_drying_sustained_minutes,
        drying_presets: localSettings.drying_presets,
        ams_humidity_thresholds: localSettings.ams_humidity_thresholds,
        stagger_enabled: localSettings.stagger_enabled,
        stagger_concurrent: localSettings.stagger_concurrent,
        stagger_interval_minutes: localSettings.stagger_interval_minutes,
        stagger_wait_for_bed: localSettings.stagger_wait_for_bed,
        stagger_strict_for_direct_dispatch: localSettings.stagger_strict_for_direct_dispatch,
        stagger_split_by_tags: localSettings.stagger_split_by_tags,
        stagger_group_tag_ids: localSettings.stagger_group_tag_ids,
        stagger_tag_limits: localSettings.stagger_tag_limits,
        stagger_split_by_location: localSettings.stagger_split_by_location,
        stagger_group_location_ids: localSettings.stagger_group_location_ids,
        stagger_location_limits: localSettings.stagger_location_limits,
        forecast_upload_seconds: localSettings.forecast_upload_seconds,
        forecast_plate_clear_minutes: localSettings.forecast_plate_clear_minutes,
        forecast_operator_absence_enabled: localSettings.forecast_operator_absence_enabled,
        forecast_operator_absence_start: localSettings.forecast_operator_absence_start,
        forecast_operator_absence_end: localSettings.forecast_operator_absence_end,
        forecast_operator_timezone: localSettings.forecast_operator_timezone,
        preheat_enabled: localSettings.preheat_enabled,
        preheat_filament_targets: localSettings.preheat_filament_targets,
        preheat_max_wait_seconds: localSettings.preheat_max_wait_seconds,
        preheat_soak_seconds: localSettings.preheat_soak_seconds,
        per_printer_mapping_expanded: localSettings.per_printer_mapping_expanded,
        date_format: localSettings.date_format,
        time_format: localSettings.time_format,
        ftp_retry_enabled: localSettings.ftp_retry_enabled,
        ftp_retry_count: localSettings.ftp_retry_count,
        ftp_retry_delay: localSettings.ftp_retry_delay,
        ftp_timeout: localSettings.ftp_timeout,
        external_url: localSettings.external_url,
        ha_enabled: localSettings.ha_enabled,
        ha_url: localSettings.ha_url,
        ha_token: localSettings.ha_token,
        library_disk_warning_gb: localSettings.library_disk_warning_gb,
        library_all_files_recursive: localSettings.library_all_files_recursive,
        camera_view_mode: localSettings.camera_view_mode,
        slice_engine: localSettings.slice_engine,
        preferred_slicer: localSettings.preferred_slicer,
        open_in_slicer: localSettings.open_in_slicer,
        use_slicer_api: localSettings.use_slicer_api,
        orcaslicer_api_url: localSettings.orcaslicer_api_url,
        bambu_studio_api_url: localSettings.bambu_studio_api_url,
        slicer_stall_timeout_minutes: localSettings.slicer_stall_timeout_minutes,
        session_max_hours: localSettings.session_max_hours,
        user_notifications_enabled: localSettings.user_notifications_enabled,
      };
      // A preference edit must not submit stale/restricted configuration from
      // the full form, even if the user's role changed while it was open.
      if (!isAdmin) {
        for (const key of Object.keys(settingsToSave)) {
          if (ADMIN_SETTING_FIELDS.has(key)) delete (settingsToSave as Record<string, unknown>)[key];
        }
      }
      // Read responses contain presence flags, never reusable credentials.
      // Blank inputs keep by omission; explicit clear/replace carry actions.
      delete settingsToSave.ha_url;
      delete settingsToSave.ha_token;
      // With a Home Assistant sensor as its source the price is the server's last reading:
      // sending the page's copy back would be a manual price, which the server refuses.
      if (settingsToSave.energy_price_source === 'homeassistant') delete settingsToSave.energy_cost_per_kwh;
      updateMutation.mutate(settingsToSave);
    }, 500);

    // Cleanup on unmount or when localSettings changes again
    return () => {
      if (saveTimeoutRef.current) {
        clearTimeout(saveTimeoutRef.current);
      }
    };
  }, [localSettings, settings, updateMutation, hasPermission, isAdmin, showToast, t, secretActions]);

  const updateSetting = useCallback(<K extends keyof AppSettings>(key: K, value: AppSettings[K]) => {
    // Gate at the point of user interaction (not in the debounced-save
    // effect — that runs on every render and would fire the toast
    // repeatedly). One toast per attempt; no local-state divergence for a
    // read-only delegated user.
    if (!hasPermission('settings:update') || (!isAdmin && ADMIN_SETTING_FIELDS.has(key))) {
      showToast(t('settings.toast.noPermissionUpdate'), 'error');
      return;
    }
    setLocalSettings(prev => prev ? { ...prev, [key]: value } : null);
  }, [hasPermission, isAdmin, showToast, t]);

  // The electricity price source. Choosing a sensor is committed by its button, not by typing:
  // the save makes the server read the sensor at once, so a half-typed entity must never reach
  // the debounced save. The draft lives here until the server holds it.
  const [priceSourceDraft, setPriceSourceDraft] = useState<{ source: 'fixed' | 'homeassistant'; entity: string } | null>(null);
  const savedPriceSource = localSettings?.energy_price_source ?? 'fixed';
  const savedPriceEntity = localSettings?.energy_price_ha_entity ?? '';
  const shownPriceSource = priceSourceDraft?.source ?? savedPriceSource;
  const shownPriceEntity = priceSourceDraft?.entity ?? savedPriceEntity;
  const canEditPriceSource = isAdmin && hasPermission('settings:update');
  const priceEntityValid = PRICE_ENTITY_PATTERN.test(shownPriceEntity.trim());
  const priceSourcePending = !!priceSourceDraft && priceSourceDraft.source === 'homeassistant' &&
    (savedPriceSource !== 'homeassistant' || savedPriceEntity !== priceSourceDraft.entity.trim());
  useEffect(() => {
    // The server holds what was drafted: the draft has done its work.
    if (priceSourceDraft && settings && (settings.energy_price_source ?? 'fixed') === priceSourceDraft.source &&
      (priceSourceDraft.source === 'fixed' || (settings.energy_price_ha_entity ?? '') === priceSourceDraft.entity.trim())) {
      setPriceSourceDraft(null);
    }
  }, [settings, priceSourceDraft]);
  const choosePriceSource = (source: 'fixed' | 'homeassistant') => {
    if (source === 'homeassistant') {
      setPriceSourceDraft({ source, entity: shownPriceEntity });
      return;
    }
    setPriceSourceDraft(null);
    if (savedPriceSource !== 'fixed') updateSetting('energy_price_source', 'fixed');
  };
  const applyPriceSensor = () => {
    if (!priceSourceDraft || !priceEntityValid) return;
    if (!canEditPriceSource) {
      showToast(t('settings.toast.noPermissionUpdate'), 'error');
      return;
    }
    const entity = priceSourceDraft.entity.trim();
    setLocalSettings(prev => prev ? { ...prev, energy_price_source: 'homeassistant', energy_price_ha_entity: entity } : prev);
  };
  const { data: priceSensorEntities } = useQuery({
    queryKey: ['ha-bindable-entities', 'energy-price'],
    queryFn: () => api.getBindableHAEntities(),
    enabled: shownPriceSource === 'homeassistant' && canEditPriceSource && !!localSettings?.ha_enabled,
    staleTime: 60_000,
    retry: false,
  });

  const haConnectionDraft = (): AppSettingsUpdate => {
    if (!localSettings) return {};
    const token = localSettings.ha_token_from_env ? {} : credentialDraft('ha_token', localSettings.ha_token,
      secretActions.ha_token, localSettings.ha_token_configured);
    const url = localSettings.ha_url_from_env ? {} : localSettings.ha_url_opaque
      ? credentialDraft('ha_url', localSettings.ha_url, secretActions.ha_url, true) : { ha_url: localSettings.ha_url };
    return { ...url, ...token, secret_actions: { ...('secret_actions' in url ? url.secret_actions : {}),
      ...('secret_actions' in token ? token.secret_actions : {}) } };
  };
  const haConnectionChanged = !!localSettings && !!settings && ((localSettings.ha_url ?? '') !== (settings.ha_url ?? '') ||
    (localSettings.ha_token ?? '') !== '' || !!secretActions.ha_url || !!secretActions.ha_token);
  const saveHAConnection = useMutation({
    mutationFn: (draft: AppSettingsUpdate) => api.updateSettings(draft),
    onSuccess: (data, submitted) => {
      serverBaselineRef.current = data;
      setLocalSettings(previous => {
        if (!previous) return previous;
        const next = { ...previous };
        if (('ha_url' in submitted || submitted.secret_actions?.ha_url) && (previous.ha_url ?? '') === (submitted.ha_url ?? '')) {
          next.ha_url = data.ha_url;
          next.ha_url_configured = data.ha_url_configured;
          next.ha_url_opaque = data.ha_url_opaque;
        }
        if (('ha_token' in submitted || submitted.secret_actions?.ha_token) && (previous.ha_token ?? '') === (submitted.ha_token ?? '')) {
          next.ha_token = '';
          next.ha_token_configured = data.ha_token_configured;
        }
        return next;
      });
      setSecretActions(previous => Object.fromEntries(Object.entries(previous).filter(([field, action]) => submitted.secret_actions?.[field] !== action)));
      queryClient.setQueryData(['settings'], data);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  const mqttConnectionFields = ['mqtt_enabled', 'mqtt_broker', 'mqtt_port', 'mqtt_use_tls', 'mqtt_tls_verify', 'mqtt_username', 'mqtt_topic_prefix'] as const;
  const mqttConnectionChanged = !!localSettings && !!settings && (mqttConnectionFields.some(field => localSettings[field] !== settings[field]) ||
    !!localSettings.mqtt_password || !!secretActions.mqtt_password);
  const mqttNeedsReplacement = !!localSettings?.mqtt_password_configured && (secretActions.mqtt_password ?? 'keep') === 'keep' &&
    ['mqtt_broker', 'mqtt_port', 'mqtt_use_tls', 'mqtt_tls_verify', 'mqtt_username'].some(field => localSettings?.[field as keyof AppSettings] !== settings?.[field as keyof AppSettings]);
  const prometheusConnectionChanged = !!localSettings && !!settings && (localSettings.prometheus_enabled !== settings.prometheus_enabled ||
    !!localSettings.prometheus_token || !!secretActions.prometheus_token);
  const invalidReplacement = (field: 'mqtt_password' | 'prometheus_token') => secretActions[field] === 'replace' && !localSettings?.[field]?.trim();
  const prometheusHasToken = secretActions.prometheus_token === 'replace' ? !!localSettings?.prometheus_token?.trim() :
    secretActions.prometheus_token !== 'clear' && !!localSettings?.prometheus_token_configured;
  const manualConnectionDraft = (kind: 'mqtt' | 'prometheus'): AppSettingsUpdate => {
    if (!localSettings) return {};
    if (kind === 'prometheus') return { prometheus_enabled: localSettings.prometheus_enabled,
      ...credentialDraft('prometheus_token', localSettings.prometheus_token, secretActions.prometheus_token, localSettings.prometheus_token_configured) };
    return { mqtt_enabled: localSettings.mqtt_enabled, mqtt_broker: localSettings.mqtt_broker, mqtt_port: localSettings.mqtt_port,
      mqtt_use_tls: localSettings.mqtt_use_tls, mqtt_tls_verify: localSettings.mqtt_tls_verify ?? false, mqtt_username: localSettings.mqtt_username, mqtt_topic_prefix: localSettings.mqtt_topic_prefix,
      ...credentialDraft('mqtt_password', localSettings.mqtt_password, secretActions.mqtt_password, localSettings.mqtt_password_configured) };
  };
  const saveManualConnection = useMutation({
    mutationFn: ({ draft }: { kind: 'mqtt' | 'prometheus'; draft: AppSettingsUpdate }) => api.updateSettings(draft),
    onSuccess: (data, { kind, draft }) => {
      serverBaselineRef.current = data;
      const secret = kind === 'mqtt' ? 'mqtt_password' : 'prometheus_token';
      setLocalSettings(previous => {
        if (!previous) return previous;
        const next = { ...previous };
        for (const field of kind === 'mqtt' ? mqttConnectionFields : ['prometheus_enabled'] as const) {
          if (previous[field] === draft[field]) Object.assign(next, { [field]: data[field] });
        }
        if ((previous[secret] ?? '') === (draft[secret] ?? '')) {
          next[secret] = '';
          next[`${secret}_configured`] = data[`${secret}_configured`];
        }
        return next;
      });
      setSecretActions(previous => previous[secret] === draft.secret_actions?.[secret] &&
        (localSettings?.[secret] ?? '') === (draft[secret] ?? '') ? Object.fromEntries(Object.entries(previous).filter(([field]) => field !== secret)) : previous);
      queryClient.setQueryData(['settings'], data);
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  // With a split on, the concurrent cap is per group, not farm-wide — so the
  // field has to say so, or the same number reads as a very different promise.
  const staggerSplitOn = !!(localSettings?.stagger_split_by_tags || localSettings?.stagger_split_by_location);

  const handleTestExternalCamera = async (printerId: number, url: string, cameraType: string, source: 'stream' | 'snapshot' = 'stream') => {
    const printer = printers?.find(item => item.id === printerId);
    const saved = source === 'snapshot' ? printer?.external_camera_snapshot_url_configured : printer?.external_camera_url_configured;
    if (!url && !saved) {
      showToast(t('settings.toast.enterCameraUrl'), 'error');
      return;
    }
    setExtCameraTestLoading(prev => ({ ...prev, [printerId]: true }));
    setExtCameraTestResults(prev => ({ ...prev, [printerId]: null }));
    try {
      const result = await api.testExternalCamera(printerId, url || undefined, cameraType, source);
      setExtCameraTestResults(prev => ({ ...prev, [printerId]: result }));
      if (result.success) {
        showToast(cameraTestMessage(t, result.resolution), 'success');
      } else {
        showToast(result.error || t('settings.toast.connectionFailed'), 'error');
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : t('settings.toast.testFailed');
      setExtCameraTestResults(prev => ({ ...prev, [printerId]: { success: false, error: message } }));
      showToast(message, 'error');
    } finally {
      setExtCameraTestLoading(prev => ({ ...prev, [printerId]: false }));
    }
  };

  // Local state for camera URL inputs (to avoid saving on every keystroke)
  const [localCameraUrls, setLocalCameraUrls] = useState<Record<number, string>>({});
  const cameraUrlSaveTimeoutRef = useRef<Record<number, ReturnType<typeof setTimeout>>>({});
  // Same debounced-save pattern for the optional snapshot URL override (#1177).
  const [localSnapshotUrls, setLocalSnapshotUrls] = useState<Record<number, string>>({});
  const snapshotUrlSaveTimeoutRef = useRef<Record<number, ReturnType<typeof setTimeout>>>({});

  const handleCameraUrlChange = (printerId: number, url: string) => {
    // Update local state immediately for responsive UI
    setLocalCameraUrls(prev => ({ ...prev, [printerId]: url }));

    // Clear existing timeout for this printer
    if (cameraUrlSaveTimeoutRef.current[printerId]) {
      clearTimeout(cameraUrlSaveTimeoutRef.current[printerId]);
    }

    // Blank means keep; removal is a separate explicit action.
    if (!url) return;
    // Debounce the save (800ms delay)
    cameraUrlSaveTimeoutRef.current[printerId] = setTimeout(() => {
      updatePrinterMutation.mutate({
        id: printerId,
        data: { external_camera_url: url, secret_actions: { external_camera_url: 'replace' } }
      });
    }, 800);
  };

  const handleSnapshotUrlChange = (printerId: number, url: string) => {
    setLocalSnapshotUrls(prev => ({ ...prev, [printerId]: url }));

    if (snapshotUrlSaveTimeoutRef.current[printerId]) {
      clearTimeout(snapshotUrlSaveTimeoutRef.current[printerId]);
    }

    if (!url) return;
    snapshotUrlSaveTimeoutRef.current[printerId] = setTimeout(() => {
      updatePrinterMutation.mutate({
        id: printerId,
        data: { external_camera_snapshot_url: url, secret_actions: { external_camera_snapshot_url: 'replace' } }
      });
    }, 800);
  };

  const handleUpdatePrinterCamera = (printerId: number, updates: { type?: string; enabled?: boolean; rotation?: number; light?: CameraLightPolicy }) => {
    const data: Partial<{ external_camera_type: string | null; external_camera_enabled: boolean; camera_rotation: number; camera_light_auto: CameraLightPolicy }> = {};
    if (updates.type !== undefined) data.external_camera_type = updates.type || null;
    if (updates.enabled !== undefined) data.external_camera_enabled = updates.enabled;
    if (updates.rotation !== undefined) data.camera_rotation = updates.rotation;
    if (updates.light !== undefined) data.camera_light_auto = updates.light;
    updatePrinterMutation.mutate({ id: printerId, data });
  };

  // ⚠️ Title, search and the tab bar are drawn before the settings arrive.
  // The gate below used to replace the whole page with a spinner, so the tabs
  // — which are local state and need nothing from the server — went with it,
  // and a slow settings query looked like a page that had failed to open.
  const pageChrome = (
    <>
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-2xl font-bold text-white flex items-center gap-3"><Settings className="w-6 h-6 text-bambu-green" />{t('settings.title')}</h1>
            <p className="text-sm text-bambu-gray">{t('settings.configureBamdude')}</p>
          </div>
          <SettingsSearchBar
            onSelect={(entry) => {
              handleTabChange(entry.tab);
              // ⚠️ Sub-tabs are not all on the same tab any more. Routing every
              // one to the users setter left a search hit landing on the right
              // tab and the wrong section of it.
              if (entry.subTab === 'marking') setFilamentSubTab('marking');
              else if (entry.subTab) setUsersSubTab(entry.subTab);
            }}
          />
        </div>

        {/* Tab Navigation */}
        <div className="flex flex-wrap gap-1 mb-4 border-b border-bambu-dark-tertiary">
          <button
            onClick={() => handleTabChange('general')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px ${
              activeTab === 'general'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            {t('settings.tabs.general')}
          </button>
          <button
            onClick={() => handleTabChange('slicing')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'slicing'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <ScanEye className="w-4 h-4" />
            {t('settings.tabs.slicing')}
          </button>
          <button
            onClick={() => handleTabChange('printing')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'printing'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Printer className="w-4 h-4" />
            {t('settings.tabs.printing')}
          </button>
          <button
            onClick={() => handleTabChange('camera')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'camera'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Video className="w-4 h-4" />
            {t('settings.tabs.camera')}
          </button>
          <button
            onClick={() => handleTabChange('filament')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'filament'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Cylinder className="w-4 h-4" />
            {t('settings.tabs.filament')}
          </button>
          <button
            onClick={() => handleTabChange('notifications')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'notifications'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Bell className="w-4 h-4" />
            {t('settings.tabs.notifications')}
            {notificationProviders && notificationProviders.length > 0 && (
              <span className="text-xs bg-bambu-dark-tertiary px-1.5 py-0.5 rounded-full">
                {notificationProviders.length}
              </span>
            )}
          </button>
          <button
            onClick={() => handleTabChange('plugs')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'plugs'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Plug className="w-4 h-4" />
            {t('settings.tabs.smartPlugs')}
            {smartPlugs && smartPlugs.length > 0 && (
              <span className="text-xs bg-bambu-dark-tertiary px-1.5 py-0.5 rounded-full">
                {smartPlugs.length}
              </span>
            )}
          </button>
          <button
            onClick={() => handleTabChange('network')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'network'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Wifi className="w-4 h-4" />
            {t('settings.tabs.network')}
            <span className={`w-2 h-2 rounded-full ${mqttStatus?.enabled ? 'bg-green-400' : 'bg-gray-500'}`} />
          </button>
          {canManageWled && (
            <button
              onClick={() => handleTabChange('wled')}
              className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
                activeTab === 'wled'
                  ? 'text-bambu-green border-bambu-green'
                  : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
              }`}
            >
              <Lightbulb className="w-4 h-4" />
              {t('settings.tabs.wled')}
            </button>
          )}
          <button
            onClick={() => handleTabChange('virtual-printer')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'virtual-printer'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Printer className="w-4 h-4" />
            {t('settings.tabs.virtualPrinter')}
            <span className={`w-2 h-2 rounded-full ${virtualPrinterRunning ? 'bg-green-400' : 'bg-gray-500'}`} />
          </button>
          <button
            onClick={() => handleTabChange('apikeys')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'apikeys'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Key className="w-4 h-4" />
            {t('settings.tabs.apiKeys')}
            {apiKeys && apiKeys.length > 0 && (
              <span className="text-xs bg-bambu-dark-tertiary px-1.5 py-0.5 rounded-full">
                {apiKeys.length}
              </span>
            )}
          </button>
          <button
            onClick={() => handleTabChange('failure-detection')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'failure-detection'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <ScanEye className="w-4 h-4" />
            {t('settings.tabs.failureDetection')}
            <span className={`w-2 h-2 rounded-full ${obicoActive ? 'bg-green-400' : 'bg-gray-500'}`} />
          </button>
          <button
            onClick={() => handleTabChange('users')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'users'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Users className="w-4 h-4" />
            {t('settings.tabs.users')}
            {authEnabled && (
              <span className="w-2 h-2 rounded-full bg-green-400" />
            )}
          </button>
          {isAdmin && (
          <button
            onClick={() => handleTabChange('backup')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              activeTab === 'backup'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Database className="w-4 h-4" />
            {t('settings.tabs.backup')}
            <span className={`w-2 h-2 rounded-full ${cloudAuthStatus?.is_authenticated && gitBackupStatus?.configured && gitBackupStatus?.enabled ? 'bg-green-400' : 'bg-gray-500'}`} />
          </button>
          )}
        </div>
    </>
  );

  if (isLoading || !localSettings) {
    return (
      <div className="p-4 space-y-4">
        {pageChrome}
        <LoadingBlock label={t('common.loading')} />
      </div>
    );
  }

  return (
    <div className="p-4 space-y-4">
      {pageChrome}
      {/* ══════ GENERAL TAB ══════ */}
      {activeTab === 'general' && (
      <div className="flex flex-col lg:flex-row gap-4">
        {/* ── Left Column ── */}
        <div className="space-y-4 lg:w-1/2">
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white">{t('settings.general')}</h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  <Globe className="w-4 h-4 inline mr-1" />
                  {t('settings.language')}
                </label>
                <Select
                  className="w-full"
                  value={i18n.language}
                  onChange={(e) => {
                    const newLang = e.target.value;
                    // Block server persist if the user lacks settings:update —
                    // without this guard the fire-and-forget api.updateSettings
                    // call below would 403 silently while a success toast flashed.
                    if (!hasPermission('settings:update')) {
                      showToast(t('settings.toast.noPermissionUpdate'), 'error');
                      return;
                    }
                    i18n.changeLanguage(newLang);
                    updateMutation.mutate({ language: newLang });
                  }}
                >
                  {availableLanguages.map((lang) => (
                    <option key={lang.code} value={lang.code}>
                      {lang.nativeName} ({lang.name})
                    </option>
                  ))}
                </Select>
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.languageDescription')}
                </p>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.defaultView')}
                </label>
                <Select
                  className="w-full"
                  value={defaultView}
                  onChange={(e) => handleDefaultViewChange(e.target.value)}
                >
                  {defaultNavItems
                    .filter((item) => ['printers', 'archives', 'queue', 'stats', 'maintenance', 'projects', 'inventory', 'files'].includes(item.id))
                    .map((item) => (
                      <option key={item.id} value={item.to}>
                        {t(item.labelKey)}
                      </option>
                    ))}
                </Select>
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.defaultViewDescription')}
                </p>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">
                    {t('settings.dateFormat')}
                  </label>
                  <Select
                    className="w-full"
                    value={localSettings.date_format || 'system'}
                    onChange={(e) => updateSetting('date_format', e.target.value as 'system' | 'us' | 'eu' | 'iso')}
                  >
                    <option value="system">{t('settings.systemDefault')}</option>
                    <option value="us">{t('settings.dateFormatUs')}</option>
                    <option value="eu">{t('settings.dateFormatEu')}</option>
                    <option value="iso">{t('settings.dateFormatIso')}</option>
                  </Select>
                </div>
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">
                    {t('settings.timeFormat')}
                  </label>
                  <Select
                    className="w-full"
                    value={localSettings.time_format || 'system'}
                    onChange={(e) => updateSetting('time_format', e.target.value as 'system' | '12h' | '24h')}
                  >
                    <option value="system">{t('settings.systemDefault')}</option>
                    <option value="12h">{t('settings.timeFormat12')}</option>
                    <option value="24h">{t('settings.timeFormat24')}</option>
                  </Select>
                </div>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Palette className="w-5 h-5" />
                {t('settings.appearance')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Theme Mode Selector */}
              <div className="flex items-center gap-2 mb-2">
                <label className="text-sm text-bambu-gray">{t('settings.theme')}:</label>
                <div className="flex gap-1">
                  {([
                    { id: 'dark', label: t('settings.themeDark') },
                    { id: 'light', label: t('settings.themeLight') },
                    { id: 'system', label: t('settings.themeSystem') },
                  ] as const).map(({ id, label }) => (
                    <button
                      key={id}
                      onClick={() => { setMode(id); showToast(t('settings.toast.settingsSaved'), 'success'); }}
                      className={`px-3 py-1 text-xs rounded-lg border transition-colors ${mode === id ? 'border-bambu-green bg-bambu-green/10 text-bambu-green' : 'border-gray-300 dark:border-bambu-dark-tertiary text-gray-500 dark:text-bambu-gray hover:text-gray-900 dark:hover:text-white cursor-pointer'}`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              {/* Dark Mode Settings */}
              <div className={`space-y-3 p-4 rounded-lg border ${resolvedMode === 'dark' ? 'border-bambu-green bg-bambu-green/5' : 'border-bambu-dark-tertiary'}`}>
                <h3 className="text-sm font-medium text-white flex items-center gap-2">
                  {t('settings.darkMode')}
                  {resolvedMode === 'dark' && <span className="text-xs text-bambu-green">{t('settings.active')}</span>}
                </h3>
                <div className="grid grid-cols-3 gap-3">
                  <div>
                    <label className="block text-xs text-bambu-gray mb-1">{t('settings.background')}</label>
                    <Select
                      size="sm"
                      className="w-full"
                      value={darkBackground}
                      onChange={(e) => { setDarkBackground(e.target.value as DarkBackground); showToast(t('settings.toast.settingsSaved'), 'success'); }}
                    >
                      <option value="neutral">{t('settings.bgNeutral')}</option>
                      <option value="warm">{t('settings.bgWarm')}</option>
                      <option value="cool">{t('settings.bgCool')}</option>
                      <option value="oled">{t('settings.bgOled')}</option>
                      <option value="slate">{t('settings.bgSlate')}</option>
                      <option value="forest">{t('settings.bgForest')}</option>
                    </Select>
                  </div>
                  <div>
                    <label className="block text-xs text-bambu-gray mb-1">{t('settings.accent')}</label>
                    <Select
                      size="sm"
                      className="w-full"
                      value={darkAccent}
                      onChange={(e) => { setDarkAccent(e.target.value as ThemeAccent); showToast(t('settings.toast.settingsSaved'), 'success'); }}
                    >
                      <option value="green">{t('settings.accentGreen')}</option>
                      <option value="teal">{t('settings.accentTeal')}</option>
                      <option value="blue">{t('settings.accentBlue')}</option>
                      <option value="orange">{t('settings.accentOrange')}</option>
                      <option value="purple">{t('settings.accentPurple')}</option>
                      <option value="red">{t('settings.accentRed')}</option>
                    </Select>
                  </div>
                  <div>
                    <label className="block text-xs text-bambu-gray mb-1">{t('settings.style')}</label>
                    <Select
                      size="sm"
                      className="w-full"
                      value={darkStyle}
                      onChange={(e) => { setDarkStyle(e.target.value as ThemeStyle); showToast(t('settings.toast.settingsSaved'), 'success'); }}
                    >
                      <option value="classic">{t('settings.styleClassic')}</option>
                      <option value="glow">{t('settings.styleGlow')}</option>
                      <option value="vibrant">{t('settings.styleVibrant')}</option>
                    </Select>
                  </div>
                </div>
              </div>

              {/* Light Mode Settings */}
              <div className={`space-y-3 p-4 rounded-lg border ${resolvedMode === 'light' ? 'border-bambu-green bg-bambu-green/5' : 'border-bambu-dark-tertiary'}`}>
                <h3 className="text-sm font-medium text-white flex items-center gap-2">
                  {t('settings.lightMode')}
                  {resolvedMode === 'light' && <span className="text-xs text-bambu-green">{t('settings.active')}</span>}
                </h3>
                <div className="grid grid-cols-3 gap-3">
                  <div>
                    <label className="block text-xs text-bambu-gray mb-1">{t('settings.background')}</label>
                    <Select
                      size="sm"
                      className="w-full"
                      value={lightBackground}
                      onChange={(e) => { setLightBackground(e.target.value as LightBackground); showToast(t('settings.toast.settingsSaved'), 'success'); }}
                    >
                      <option value="neutral">{t('settings.bgNeutral')}</option>
                      <option value="warm">{t('settings.bgWarm')}</option>
                      <option value="cool">{t('settings.bgCool')}</option>
                    </Select>
                  </div>
                  <div>
                    <label className="block text-xs text-bambu-gray mb-1">{t('settings.accent')}</label>
                    <Select
                      size="sm"
                      className="w-full"
                      value={lightAccent}
                      onChange={(e) => { setLightAccent(e.target.value as ThemeAccent); showToast(t('settings.toast.settingsSaved'), 'success'); }}
                    >
                      <option value="green">{t('settings.accentGreen')}</option>
                      <option value="teal">{t('settings.accentTeal')}</option>
                      <option value="blue">{t('settings.accentBlue')}</option>
                      <option value="orange">{t('settings.accentOrange')}</option>
                      <option value="purple">{t('settings.accentPurple')}</option>
                      <option value="red">{t('settings.accentRed')}</option>
                    </Select>
                  </div>
                  <div>
                    <label className="block text-xs text-bambu-gray mb-1">{t('settings.style')}</label>
                    <Select
                      size="sm"
                      className="w-full"
                      value={lightStyle}
                      onChange={(e) => { setLightStyle(e.target.value as ThemeStyle); showToast(t('settings.toast.settingsSaved'), 'success'); }}
                    >
                      <option value="classic">{t('settings.styleClassic')}</option>
                      <option value="glow">{t('settings.styleGlow')}</option>
                      <option value="vibrant">{t('settings.styleVibrant')}</option>
                    </Select>
                  </div>
                </div>
              </div>

              <p className="text-xs text-bambu-gray">
                {t('settings.themeToggleHint')}
              </p>

              {/* Per-browser, not per-account: a wall display wants this, the
                  same person's laptop may not — so it is stored locally and
                  never synced to the server (#2681). */}
              <div className="flex items-center justify-between pt-2 border-t border-bambu-dark-tertiary">
                <div className="min-w-0 pr-4">
                  <label className="block text-sm text-white">{t('settings.progressInTitle')}</label>
                  <p className="text-xs text-bambu-gray mt-0.5">{t('settings.progressInTitleHint')}</p>
                </div>
                <Toggle
                  checked={progressInTitle}
                  onChange={(checked) => setProgressInTitle(checked)}
                  aria-label={t('settings.progressInTitle')}
                />
              </div>
              {progressInTitle && (
                <div className="flex items-center justify-between gap-4">
                  <label htmlFor="tab-display" className="block text-sm text-white">{t('settings.tabDisplay')}</label>
                  <Select
                    id="tab-display"
                    value={tabDisplay}
                    onChange={(e) => setTabDisplay(e.target.value === 'time' ? 'time' : 'percentage')}
                  >
                    <option value="percentage">{t('settings.tabDisplayPercentage')}</option>
                    <option value="time">{t('settings.tabDisplayTime')}</option>
                  </Select>
                </div>
              )}
            </CardContent>
          </Card>

          {/* Sidebar Links */}
          <ExternalLinksSettings />

          {/* Sidebar Order */}
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white">{t('settings.sidebar')}</h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-white">{t('settings.sidebarOrder')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.sidebarOrderDescription')}
                    {authEnabled && hasPermission('settings:update') && ` ${t('settings.sidebarOrderSetDefaultHint')}`}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={handleResetSidebarOrder}
                  >
                    <RotateCcw className="w-4 h-4" />
                    {t('settings.reset')}
                  </Button>
                  {authEnabled && hasPermission('settings:update') && (
                    <div className="flex items-center gap-2">
                      <span className="text-sm text-bambu-gray whitespace-nowrap">{t('settings.setDefault')}</span>
                      <Toggle
                        checked={isDefaultSidebarEnabled}
                        onChange={handleToggleDefaultSidebarOrder}
                        disabled={isLoading}
                      />
                    </div>
                  )}
                </div>
              </div>
            </CardContent>
          </Card>

        </div>

        {/* ── /Left Column ── */}

        {/* ── Right Column ── */}
        <div className="space-y-4 lg:w-1/2">

          {/* Archive Settings */}
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white">{t('settings.archiveSettings')}</h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.captureFinishPhoto')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.captureFinishPhotoDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.capture_finish_photo}
                    onChange={(e) => updateSetting('capture_finish_photo', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              {localSettings.capture_finish_photo && ffmpegStatus && !ffmpegStatus.installed && (
                <div className="flex items-start gap-2 p-3 bg-yellow-500/10 border border-yellow-500/30 rounded-lg">
                  <AlertTriangle className="w-5 h-5 text-yellow-500 flex-shrink-0 mt-0.5" />
                  <div className="text-sm">
                    <p className="text-yellow-500 font-medium">{t('settings.ffmpegNotInstalled')}</p>
                    <p className="text-bambu-gray mt-1">
                      {t('settings.ffmpegRequired')}
                    </p>
                  </div>
                </div>
              )}

              {/* Tidy the printer up once BamDude has the recording. Opt-in:
                  having a copy is not the same as nobody needing it on the
                  machine, where it can still be watched from the screen or
                  carried away on the card. */}
              <div className="flex items-center justify-between">
                <div className="min-w-0 pr-4">
                  <p className="text-sm text-white">{t('settings.deleteTimelapseAfterAttach')}</p>
                  <p className="text-xs text-bambu-gray mt-0.5">
                    {t('settings.deleteTimelapseAfterAttachDesc')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer shrink-0">
                  <input
                    type="checkbox"
                    className="sr-only peer"
                    checked={localSettings.delete_timelapse_after_attach ?? false}
                    onChange={(e) => updateSetting('delete_timelapse_after_attach', e.target.checked)}
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              <ArchiveCleanupSettingsBlock
                enabled={localSettings.archive_3mf_retention_enabled ?? false}
                days={localSettings.archive_3mf_retention_days ?? 30}
                onChangeEnabled={(v) => updateSetting('archive_3mf_retention_enabled', v)}
                onChangeDays={(v) => updateSetting('archive_3mf_retention_days', v)}
              />

              {/* Archive trash retention (#1008 follow-up). Admin-only —
                  gated on archives:purge. The trash sweeper hard-deletes
                  manually-trashed archives after the retention window;
                  bulk auto-purge by activity age was removed in 0.4.2 in
                  favour of the per-design 3MF cleanup above. */}
              {canPurgeArchives && archiveTrashSettings && (
                <div className="border-t border-bambu-dark-tertiary pt-3 mt-3 space-y-3">
                  <div className="flex items-center gap-2">
                    <Trash2 className="w-4 h-4 text-bambu-green" />
                    <h3 className="text-sm font-semibold text-white">{t('archiveAutoPurge.sectionTitle')}</h3>
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('archiveAutoPurge.retentionLabel')}
                    </label>
                    <div className="flex items-center gap-2">
                      <NumberInput
                        min={1}
                        max={365}
                        value={archiveTrashSettings.retention_days}
                        onCommit={(v) => updateArchiveTrashSettingsMutation.mutate({ retention_days: v })}
                        integer
                        fallback={1}
                        className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <span className="text-bambu-gray">{t('archiveAutoPurge.days')}</span>
                    </div>
                    <p className="text-xs text-bambu-gray mt-1">
                      {t('archiveAutoPurge.retentionDescription')}
                    </p>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

          {/* File Manager */}
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <FileText className="w-5 h-5 text-bambu-green" />
                {t('settings.fileManager')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.lowDiskSpaceWarning')}
                </label>
                <div className="flex items-center gap-2">
                  <NumberInput
                    min={0.5}
                    max={100}
                    step="0.5"
                    value={localSettings.library_disk_warning_gb ?? 5}
                    onChange={(v) => updateSetting('library_disk_warning_gb', v)}
                    fallback={5}
                    className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                  <span className="text-bambu-gray">GB</span>
                </div>
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.lowDiskSpaceDescription')}
                </p>
              </div>

              <div className="flex items-center justify-between border-t border-bambu-dark-tertiary pt-4">
                <div className="pr-4">
                  <p className="text-white">{t('settings.allFilesRecursive')}</p>
                  <p className="text-sm text-bambu-gray">{t('settings.allFilesRecursiveDescription')}</p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.library_all_files_recursive ?? false}
                    onChange={(e) => updateSetting('library_all_files_recursive', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              {/* Library auto-purge + trash (#1008). Admin-only — without
                  library:purge there's no way to trigger a bulk purge anyway.
                  Layout mirrors the archive cleanup card above:
                    1. Auto-purge toggle with show/hide of its expanded
                       controls (days + include-never-printed).
                    2. Trash retention block at the bottom (always visible
                       — used by both auto-purge and manual delete paths). */}
              {canPurge && trashSettings && (
                <>
                  <div className="border-t border-bambu-dark-tertiary pt-4">
                    <div className="flex items-center justify-between mb-3">
                      <div>
                        <p className="text-white">{t('libraryAutoPurge.enableLabel')}</p>
                        <p className="text-sm text-bambu-gray">{t('libraryAutoPurge.enableDescription')}</p>
                      </div>
                      <label className="relative inline-flex items-center cursor-pointer">
                        <input
                          type="checkbox"
                          checked={trashSettings.auto_purge_enabled}
                          onChange={(e) => saveTrashSettings({ auto_purge_enabled: e.target.checked })}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                    </div>

                    {trashSettings.auto_purge_enabled && (
                      <div className="space-y-3 pl-1">
                        <div>
                          <label className="block text-sm text-bambu-gray mb-1">
                            {t('libraryAutoPurge.ageLabel')}
                          </label>
                          <div className="flex items-center gap-2">
                            <NumberInput
                              min={7}
                              max={3650}
                              value={trashSettings.auto_purge_days}
                              onCommit={(v) => saveTrashSettings({ auto_purge_days: v })}
                              integer
                              fallback={7}
                              className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                            />
                            <span className="text-bambu-gray">{t('libraryAutoPurge.days')}</span>
                          </div>
                          <p className="text-xs text-bambu-gray mt-1">
                            {t('libraryAutoPurge.ageDescription')}
                          </p>
                        </div>

                        <label className="flex items-center gap-2 text-sm text-white cursor-pointer">
                          <input
                            type="checkbox"
                            checked={trashSettings.auto_purge_include_never_printed}
                            onChange={(e) => saveTrashSettings({ auto_purge_include_never_printed: e.target.checked })}
                            className="accent-bambu-green rounded border-bambu-dark-tertiary"
                          />
                          {t('libraryAutoPurge.includeNeverPrinted')}
                        </label>

                        <LastNextRunCards
                          lastRunAt={libraryAutoPurgeStatus?.last_run?.finished_at ?? null}
                          lastRunSummary={
                            libraryAutoPurgeStatus?.last_run
                              ? libraryAutoPurgeStatus.last_run.moved >= 0
                                ? t('libraryAutoPurge.lastRunSummary', {
                                    moved: libraryAutoPurgeStatus.last_run.moved,
                                  })
                                : t('libraryAutoPurge.lastRunCountUnknown')
                              : null
                          }
                          nextRunAt={libraryAutoPurgeStatus?.next_run_at ?? null}
                          nextRunHint={t('libraryAutoPurge.nextRunHint')}
                          autoEnabled={trashSettings.auto_purge_enabled}
                        />
                      </div>
                    )}
                  </div>

                  <div className="border-t border-bambu-dark-tertiary pt-3 mt-3 space-y-3">
                    <div className="flex items-center gap-2">
                      <Trash2 className="w-4 h-4 text-bambu-green" />
                      <h3 className="text-sm font-semibold text-white">{t('libraryAutoPurge.sectionTitle')}</h3>
                    </div>

                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('libraryAutoPurge.retentionLabel')}
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          min={1}
                          max={365}
                          value={trashSettings.retention_days}
                          onCommit={(v) => saveTrashSettings({ retention_days: v })}
                          integer
                          fallback={1}
                          className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">{t('libraryAutoPurge.days')}</span>
                      </div>
                      <p className="text-xs text-bambu-gray mt-1">
                        {t('libraryAutoPurge.retentionDescription')}
                      </p>
                    </div>
                  </div>
                </>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white">{t('settings.updates')}</h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-xs font-medium text-bambu-gray uppercase tracking-wider">{t('settings.printerFirmware')}</p>
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.checkPrinterFirmware')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.checkFirmwareDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.check_printer_firmware ?? true}
                    onChange={(e) => updateSetting('check_printer_firmware', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              <div className="border-t border-bambu-dark-tertiary pt-4">
                <p className="text-xs font-medium text-bambu-gray uppercase tracking-wider mb-4">{t('settings.bamdudeSoftware')}</p>
              </div>
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.checkForUpdatesLabel')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.autoCheckDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.check_updates}
                    onChange={(e) => updateSetting('check_updates', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              <div className={`flex items-center justify-between ${!localSettings.check_updates ? 'opacity-50' : ''}`}>
                <div>
                  <p className="text-white">{t('settings.includeBetaUpdates')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.includeBetaUpdatesDesc')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.include_beta_updates ?? false}
                    onChange={(e) => updateSetting('include_beta_updates', e.target.checked)}
                    disabled={!localSettings.check_updates}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.telemetry')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.telemetryDesc')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.telemetry_enabled ?? true}
                    onChange={(e) => updateSetting('telemetry_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              <div>
                <div className="flex items-center justify-between mb-2">
                  <div>
                    <p className="text-white">{t('settings.currentVersion')}</p>
                    <p className="text-sm text-bambu-gray">v{versionInfo?.version || '...'}</p>
                    <button
                      type="button"
                      onClick={() => setShowLicences(true)}
                      className="text-sm text-bambu-gray hover:text-white underline transition-colors"
                    >
                      {t('settings.licences.open')}
                    </button>
                  </div>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => refetchUpdateCheck()}
                    disabled={isCheckingUpdate}
                  >
                    {isCheckingUpdate ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <RefreshCw className="w-4 h-4" />
                    )}
                    {t('settings.checkNow')}
                  </Button>
                </div>

                {updateCheck?.update_available ? (
                  <div className="mt-4 p-3 bg-bambu-green/10 border border-bambu-green/30 rounded-lg">
                    <div className="flex items-start justify-between">
                      <div>
                        <p className="text-bambu-green font-medium">
                          Update available: v{updateCheck.latest_version}
                        </p>
                        {updateCheck.release_name && updateCheck.release_name !== updateCheck.latest_version && (
                          <p className="text-sm text-bambu-gray">{updateCheck.release_name}</p>
                        )}
                      </div>
                      <div className="flex items-center gap-2">
                        {updateCheck.release_notes && (
                          <button
                            onClick={() => setShowReleaseNotes(true)}
                            className="text-bambu-gray hover:text-white transition-colors text-sm underline"
                          >
                            {t('settings.releaseNotes')}
                          </button>
                        )}
                        {updateCheck.release_url && (
                          <a
                            href={updateCheck.release_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="text-bambu-gray hover:text-white transition-colors"
                            title={t('settings.viewReleaseOnGitHub')}
                          >
                            <ExternalLink className="w-4 h-4" />
                          </a>
                        )}
                      </div>
                    </div>

                    {updateStatus?.status === 'downloading' || updateStatus?.status === 'installing' ? (
                      <div className="mt-3">
                        <div className="flex items-center gap-2 text-sm text-bambu-gray">
                          <Loader2 className="w-4 h-4 animate-spin" />
                          <span>{updateStatus.message}</span>
                        </div>
                        <div className="mt-2 w-full bg-bambu-dark-tertiary rounded-full h-2">
                          <div
                            className="bg-bambu-green h-2 rounded-full transition-all duration-300"
                            style={{ width: `${updateStatus.progress}%` }}
                          />
                        </div>
                      </div>
                    ) : updateStatus?.status === 'complete' ? (
                      <>
                        <div className="mt-3 p-2 bg-bambu-green/20 rounded text-sm text-bambu-green">
                          {updateStatus.message}
                        </div>
                        <StepPreviewUpdateNote code={updateStatus.step_preview} />
                      </>
                    ) : updateStatus?.status === 'error' ? (
                      <div className="mt-3 p-2 bg-red-100 dark:bg-red-500/20 rounded text-sm text-red-700 dark:text-red-400">
                        {updateStatus.error || updateStatus.message}
                      </div>
                    ) : updateCheck?.is_ha_addon ? (
                      // HA addon installs defer to Home Assistant Supervisor for
                      // updates — point operator at the HA UI instead of rendering
                      // the docker-compose snippet (which they can't act on, since
                      // Supervisor owns the addon lifecycle). Must precede the
                      // is_docker branch — HA addons ARE Docker.
                      <div className="mt-3 p-3 bg-bambu-dark-tertiary rounded-lg">
                        <p className="text-sm text-bambu-gray">
                          {t('settings.updateViaHomeAssistant')}
                        </p>
                      </div>
                    ) : updateCheck?.is_docker ? (
                      // Docker installs aren't updated in-app — instead show the
                      // operator the exact commands they need for both common
                      // shapes (image-pull from Docker Hub / GHCR, and source-
                      // build with `compose build`). Pre-fix this was a single
                      // `docker compose pull && up -d` snippet which silently
                      // didn't work for any beta tag (`:latest` doesn't track
                      // betas) or any pinned image tag (pull would re-fetch the
                      // pinned version, no-op'ing the upgrade).
                      <div className="mt-3 space-y-3">
                        {/* Image-based path — most common */}
                        <div className="p-3 bg-bambu-dark-tertiary rounded-lg">
                          <p className="text-sm font-medium text-white mb-1">
                            {t('settings.dockerImagePullTitle')}
                          </p>
                          <p className="text-xs text-bambu-gray mb-2">
                            {updateCheck.is_prerelease
                              ? t('settings.dockerImagePullBeta')
                              : t('settings.dockerImagePullStable')}
                          </p>
                          <div className="relative">
                            <code className="block text-xs bg-bambu-dark p-2 pr-9 rounded text-bambu-green font-mono whitespace-pre-wrap break-all">
                              {`# docker-compose.yml\nimage: ghcr.io/kainpl/bamdude:${updateCheck.is_prerelease ? updateCheck.latest_version : (updateCheck.latest_version ?? 'latest')}\n\n# then\n${composeCdPrefix}docker compose pull && docker compose up -d`}
                            </code>
                            <CopyButton
                              value={`${composeCdPrefix}docker compose pull && docker compose up -d`}
                              className="absolute top-1 right-1 p-1 rounded hover:bg-bambu-dark-tertiary text-bambu-gray hover:text-white transition-colors"
                            />
                          </div>
                        </div>

                        {/* Source-build path — less common but supported */}
                        <div className="p-3 bg-bambu-dark-tertiary rounded-lg">
                          <p className="text-sm font-medium text-white mb-1">
                            {t('settings.dockerSourceBuildTitle')}
                          </p>
                          <p className="text-xs text-bambu-gray mb-2">
                            {t('settings.dockerSourceBuildHint')}
                          </p>
                          <div className="relative">
                            <code className="block text-xs bg-bambu-dark p-2 pr-9 rounded text-bambu-green font-mono whitespace-pre-wrap break-all">
                              {`${composeCdPrefix}git fetch origin --tags --prune --force\ngit checkout v${updateCheck.latest_version ?? '<tag>'}\ndocker compose build --pull\ndocker compose up -d`}
                            </code>
                            <CopyButton
                              value={`${composeCdPrefix}git fetch origin --tags --prune --force && git checkout v${updateCheck.latest_version ?? '<tag>'} && docker compose build --pull && docker compose up -d`}
                              className="absolute top-1 right-1 p-1 rounded hover:bg-bambu-dark-tertiary text-bambu-gray hover:text-white transition-colors"
                            />
                          </div>
                          {/* The one place the operator can fix a wrong guess,
                              and the only place the field exists at all — it
                              means nothing outside these instructions. */}
                          <div className="mt-2">
                            <label className="block text-xs text-bambu-gray mb-1">
                              {t('settings.composeDirLabel')}
                            </label>
                            <input
                              type="text"
                              value={composeDirInput}
                              onChange={(e) => setComposeDirInput(e.target.value)}
                              onBlur={() => {
                                const next = composeDirInput.trim();
                                if (next === (settings?.docker_compose_dir ?? '')) return;
                                updateMutation.mutate({ docker_compose_dir: next });
                              }}
                              placeholder={updateCheck.compose_dir_detected || '/opt/bamdude'}
                              className="w-full px-3 py-1.5 text-xs bg-bambu-dark border border-bambu-dark-tertiary rounded text-white font-mono focus:border-bambu-green focus:outline-none"
                            />
                            <p className="text-[11px] text-bambu-gray mt-1">{t('settings.composeDirHint')}</p>
                          </div>
                        </div>
                      </div>
                    ) : updateCheck?.is_windows_installer ? (
                      // Windows installer installs have no .git + no bundled
                      // git.exe, so the in-app git-fetch path can't run. Surface
                      // a link to the release .exe instead — the user re-runs
                      // the installer like any other Windows app (DATA_DIR is
                      // preserved), matching the Discord/Spotify update model.
                      <div className="mt-3 space-y-3">
                        <div className="p-3 bg-bambu-dark-tertiary rounded-lg">
                          <p className="text-sm text-bambu-gray">{t('settings.updateViaWindowsInstaller')}</p>
                        </div>
                        <a
                          href={updateCheck.installer_download_url || updateCheck.release_url || `https://github.com/kainpl/bamdude/releases/tag/v${updateCheck.latest_version}`}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center justify-center gap-2 mt-1 px-4 py-2 bg-bambu-green hover:bg-bambu-green-light text-white rounded-lg text-sm font-medium transition-colors min-h-[44px] md:min-h-0"
                        >
                          <Download className="w-4 h-4" />
                          {t('settings.downloadWindowsInstaller', { version: updateCheck.latest_version })}
                        </a>
                      </div>
                    ) : (
                      <Button
                        className="mt-3"
                        onClick={() => applyUpdateMutation.mutate(updateCheck?.latest_version ?? undefined)}
                        disabled={applyUpdateMutation.isPending}
                      >
                        {applyUpdateMutation.isPending ? (
                          <Loader2 className="w-4 h-4 animate-spin" />
                        ) : (
                          <Download className="w-4 h-4" />
                        )}
                        {t('settings.installUpdate')}
                      </Button>
                    )}
                  </div>
                ) : updateCheck?.error ? (
                  <div className="mt-2 p-2 bg-red-50 dark:bg-red-500/10 border border-red-300 dark:border-red-500/30 rounded text-sm text-red-700 dark:text-red-400">
                    {t('settings.failedToCheckUpdates', { error: updateCheck.error })}
                  </div>
                ) : updateCheck && !updateCheck.update_available ? (
                  <p className="mt-2 text-sm text-bambu-gray">
                    {t('settings.latestVersionRunning')}
                  </p>
                ) : null}
              </div>
            </CardContent>
          </Card>

          {/* Data Management */}
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white">{t('settings.dataManagement')}</h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <RetentionCard
                values={(settings ?? {}) as Record<string, number | undefined>}
                onSave={(patch) => updateMutation.mutate(patch)}
                saving={updateMutation.isPending}
              />

              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.clearNotificationLogs')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.clearNotificationLogsDescription')}
                  </p>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setShowClearLogsConfirm(true)}
                >
                  <Trash2 className="w-4 h-4" />
                  {t('common.clear')}
                </Button>
              </div>
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.resetUiPreferences')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.resetUiPreferencesDescription')}
                  </p>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setShowClearStorageConfirm(true)}
                >
                  <Trash2 className="w-4 h-4" />
                  {t('settings.reset')}
                </Button>
              </div>
              {dbIsSqlite && (
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.optimizeDatabase')}</p>
                    <p className="text-sm text-bambu-gray">
                      {t('settings.optimizeDatabaseDescription')}
                    </p>
                  </div>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={async () => {
                      try {
                        const result = await api.optimizeDatabase();
                        if (result.success) {
                          const sizeMb = (result.db_size / 1024 / 1024).toFixed(1);
                          showToast(t('settings.toast.databaseOptimized', { size: sizeMb }));
                        }
                      } catch {
                        showToast(t('settings.toast.databaseOptimizeFailed'), 'error');
                      }
                    }}
                  >
                    <Database className="w-4 h-4" />
                    {t('settings.optimize')}
                  </Button>
                </div>
              )}
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.logRetention', 'Log retention')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t(
                      'settings.logRetentionDescription',
                      'How many daily log files (bamdude-YYYY-MM-DD.log) to keep on disk. Older archives are auto-deleted on each midnight rotation. Live bamdude.log is unaffected.',
                    )}
                  </p>
                </div>
                <div className="flex items-center gap-2 flex-shrink-0">
                  <NumberInput
                    min={1}
                    max={365}
                    value={localSettings.log_retention_days ?? 7}
                    onChange={(v) => updateSetting('log_retention_days', v)}
                    integer
                    fallback={7}
                    className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                  <span className="text-bambu-gray text-sm">{t('common.days')}</span>
                </div>
              </div>
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.slowQueryMs', 'Slow query log')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t(
                      'settings.slowQueryMsDescription',
                      'Log a warning for any database statement slower than this. 0 turns it off. The log records the statement text only — never the values bound to it.',
                    )}
                  </p>
                </div>
                <div className="flex items-center gap-2 flex-shrink-0">
                  <NumberInput
                    min={0}
                    max={60000}
                    value={localSettings.slow_query_ms ?? 0}
                    // 0 is a meaningful value (off); an emptied field settles on it.
                    onChange={(v) => updateSetting('slow_query_ms', v)}
                    integer
                    fallback={0}
                    className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                  <span className="text-bambu-gray text-sm">{t('common.ms', 'ms')}</span>
                </div>
              </div>
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.slowRequestMs', 'Slow request log')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t(
                      'settings.slowRequestMsDescription',
                      'Log a warning for any API request slower than this, with how many database statements it ran and how long they took. 0 turns it off.',
                    )}
                  </p>
                </div>
                <div className="flex items-center gap-2 flex-shrink-0">
                  <NumberInput
                    min={0}
                    max={600000}
                    value={localSettings.slow_request_ms ?? 0}
                    onChange={(v) => updateSetting('slow_request_ms', v)}
                    integer
                    fallback={0}
                    className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                  <span className="text-bambu-gray text-sm">{t('common.ms', 'ms')}</span>
                </div>
              </div>
              <div className="pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.storageUsage', 'Storage Usage')}</p>
                    <p className="text-sm text-bambu-gray">
                      {t('settings.storageUsageDescription', 'Breakdown of data usage by category')}
                    </p>
                  </div>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={handleStorageUsageRefresh}
                    disabled={storageUsageFetching || storageUsageRefreshing}
                  >
                    <RefreshCw
                      className={`w-4 h-4 ${storageUsageFetching || storageUsageRefreshing ? 'animate-spin' : ''}`}
                    />
                    {t('common.refresh', 'Refresh')}
                  </Button>
                </div>
                <div className="mt-3">
                  {storageUsageLoading ? (
                    <div className="flex items-center gap-2 text-sm text-bambu-gray">
                      <Loader2 className="w-4 h-4 animate-spin" />
                      {t('common.loading', 'Loading')}
                    </div>
                  ) : storageUsage ? (
                    <>
                      <div className="w-full h-3 bg-bambu-dark rounded-full overflow-hidden flex">
                        {storageUsage.categories
                          .filter((category) => category.bytes > 0)
                          .map((category, index) => (
                            <div
                              key={category.key}
                              className={`${getStorageColor(category.key, index)} h-full`}
                              style={{ width: `${category.percent_of_total}%` }}
                              title={`${category.label}: ${category.formatted}`}
                            />
                          ))}
                      </div>
                      <div className="mt-3 flex flex-wrap gap-3">
                        {storageUsage.categories
                          .filter((category) => category.bytes > 0)
                          .map((category, index) => (
                            <div key={category.key} className="flex items-center gap-2 text-xs">
                              <span
                                className={`w-3 h-3 rounded-full ${getStorageColor(category.key, index)}`}
                              />
                              <span className="text-bambu-gray">{category.label}</span>
                              <span className="text-white">{category.formatted}</span>
                              <span className="text-bambu-gray">({category.percent_of_total.toFixed(1)}%)</span>
                            </div>
                          ))}
                      </div>
                      <div className="mt-2 text-xs text-bambu-gray">
                        {t('settings.storageUsageTotal', 'Total')}: <span className="text-white">{storageUsage.total_formatted}</span>
                        {storageUsage.scan_errors > 0 && (
                          <span className="ml-2 text-amber-700 dark:text-amber-400">
                            {t('settings.storageUsageErrors', 'Scan errors')}: {storageUsage.scan_errors}
                          </span>
                        )}
                      </div>
                      {storageUsage.other_breakdown?.length > 0 && (
                        <div className="mt-4">
                          <p className="text-xs text-bambu-gray mb-2">
                            {t('settings.storageUsageOtherBreakdown', 'Other breakdown')}
                          </p>
                          <div className="space-y-2">
                            {storageUsage.other_breakdown.map((item) => (
                              <div key={`${item.bucket}-${item.kind}`} className="flex items-center justify-between text-xs">
                                <div className="flex items-center gap-2">
                                  <span className="text-white">{item.label}</span>
                                  <span
                                    className={`px-2 py-0.5 rounded-full border ${
                                      item.kind === 'system'
                                        ? 'border-slate-500 text-slate-300'
                                        : 'border-bambu-green text-bambu-green'
                                    }`}
                                  >
                                    {item.kind === 'system'
                                      ? t('settings.storageUsageSystem', 'System')
                                      : t('settings.storageUsageData', 'Data')}
                                  </span>
                                </div>
                                <div className="flex items-center gap-2 text-bambu-gray">
                                  <span className="text-white">{item.formatted}</span>
                                  <span>({item.percent_of_total.toFixed(1)}%)</span>
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </>
                  ) : (
                    <p className="text-sm text-bambu-gray">
                      {t('settings.storageUsageUnavailable', 'Storage usage data is unavailable')}
                    </p>
                  )}
                </div>
              </div>
              <div className="flex items-center justify-between pt-4 border-t border-bambu-dark-tertiary">
                <div>
                  <p className="text-white">{t('settings.backupRestore')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.backupRestoreDescription')}
                  </p>
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => handleTabChange('backup')}
                >
                  <Database className="w-4 h-4" />
                  {t('settings.goToBackup')}
                </Button>
              </div>
            </CardContent>
          </Card>

          {/* Details for documents — copied into each new dispatch note (spec workshop-dispatch-notes,
              rule 11); on General since WS-13 E12 J07 (the owner's call, 2026-10-03). */}
          <DocumentSupplierCard
            values={{
              name: localSettings.document_supplier_name ?? '',
              address: localSettings.document_supplier_address ?? '',
              phone: localSettings.document_supplier_phone ?? '',
              code: localSettings.document_supplier_code ?? '',
              iban: localSettings.document_supplier_iban ?? '',
            }}
            onChange={(key, value) => updateSetting(key, value)}
          />
        </div>
        {/* ── /Right Column ── */}
      </div>
      )}
      {/* ══════ /GENERAL TAB ══════ */}

      {/* ══════ SLICING TAB ══════ */}
      {activeTab === 'slicing' && localSettings && (
        <div id="tab-slicing" className="space-y-4">
          <Card id="card-slicer-configuration">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <ScanEye className="w-5 h-5" />
                {t('settings.tabs.slicing')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Where slicing runs. Rendered only once more than one engine is
                  actually usable — while the sidecar is the only one, a picker
                  with a single entry is noise, and an entry the user can see
                  but never select reads as a broken feature. Adding a browser
                  engine to lib/sliceEngines.ts is what makes this appear. */}
              {hasEngineChoice() && (
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.sliceEngine')}</label>
                  <Select
                    className="w-full"
                    value={resolveEngine(localSettings.slice_engine)}
                    onChange={(e) => updateSetting('slice_engine', e.target.value as SliceEngineId)}
                  >
                    {availableEngines().map((engine) => (
                      <option key={engine.id} value={engine.id}>
                        {t(engine.labelKey)}
                      </option>
                    ))}
                  </Select>
                  <p className="text-xs text-bambu-gray mt-1">
                    {t(
                      availableEngines().find((e) => e.id === resolveEngine(localSettings.slice_engine))
                        ?.descriptionKey ?? 'settings.sliceEngineSidecarHint',
                    )}
                  </p>
                </div>
              )}
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.preferredSlicer')}
                </label>
                <Select
                  className="w-full"
                  value={localSettings.preferred_slicer ?? 'bambu_studio'}
                  onChange={(e) => updateSetting('preferred_slicer', e.target.value as 'bambu_studio' | 'orcaslicer')}
                >
                  <option value="bambu_studio">{t('settings.slicerBambuStudio')}</option>
                  <option value="orcaslicer">{t('settings.slicerOrcaSlicer')}</option>
                </Select>
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.preferredSlicerDescription')}
                </p>
                {/* Upstream OrcaSlicer 2.3.2 / 2.4.0-dev have two known
                    CLI bugs that block slicing many Bambu-authored 3MFs:
                    a SIGSEGV on painted multi-extruder 3MFs (#12426) and
                    a strict range-check on sentinel parameter values
                    BambuStudio writes by default. Until the upstream
                    fixes land, surface a clear warning when a user has
                    OrcaSlicer selected so they know what to expect; we
                    don't auto-switch them in case they're testing. */}
                {(localSettings.preferred_slicer ?? 'bambu_studio') === 'orcaslicer' && (
                  <div
                    role="alert"
                    className="text-xs text-amber-800 dark:text-amber-200 bg-amber-50 dark:bg-amber-900/20 border border-amber-300 dark:border-amber-700/40 rounded p-2 mt-2"
                  >
                    {t(
                      'settings.orcaslicerKnownIssuesWarning',
                      'OrcaSlicer 2.3.2 / 2.4.0-dev have known CLI bugs that block slicing many Bambu-authored 3MFs — see upstream issues #12426 (segfault on painted multi-extruder files) and #13386 (parameter-range strict-validation reject). Bambu Studio is recommended until the upstream fixes land.',
                    )}
                  </div>
                )}
              </div>

              {/* Desktop "Open in Slicer" override. Independent of the API
                  slicer so a user can slice via one sidecar but open files
                  locally in the other application. */}
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.openInSlicerLabel')}
                </label>
                <Select
                  className="w-full"
                  value={localSettings.open_in_slicer ?? ''}
                  onChange={(e) =>
                    updateSetting(
                      'open_in_slicer',
                      e.target.value === '' ? null : (e.target.value as 'bambu_studio' | 'orcaslicer'),
                    )
                  }
                >
                  <option value="">{t('settings.openInSlicerInherit')}</option>
                  <option value="bambu_studio">{t('settings.slicerBambuStudio')}</option>
                  <option value="orcaslicer">{t('settings.slicerOrcaSlicer')}</option>
                </Select>
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.openInSlicerDescription')}
                </p>
              </div>

              {/* Server-side slicing sidecar. The per-engine URL fields override
                  env defaults; both must be reachable from BamDude. */}
              <div className="border-t border-bambu-dark-tertiary/40 pt-4 space-y-4">
                <label className="flex items-start gap-3 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.use_slicer_api ?? false}
                    onChange={(e) => updateSetting('use_slicer_api', e.target.checked)}
                    className="accent-bambu-green mt-0.5 w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <span className="flex-1">
                    <span className="block text-sm text-white">
                      {t('settings.useSlicerApi', 'Enable server-side slicing')}
                    </span>
                    <span className="block text-xs text-bambu-gray mt-0.5">
                      {t(
                        'settings.useSlicerApiDescription',
                        'Surface the Slice action on STL/3MF/STEP files. Requires a running OrcaSlicer or BambuStudio HTTP sidecar.',
                      )}
                    </span>
                  </span>
                </label>
                {(localSettings.use_slicer_api ?? false) && (
                  <>
                    <p className="text-xs text-bambu-gray/80 italic">
                      {t(
                        'settings.bothSlicersHint',
                        'When both URLs are set and reachable, the Slice modal lets you pick which slicer to use per file.',
                      )}
                    </p>
                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="block text-sm text-bambu-gray">
                          {t('settings.orcaslicerApiUrl', 'OrcaSlicer API URL')}
                        </label>
                        <SlicerHealthIndicator slicer="orcaslicer" variant="inline" />
                      </div>
                      <input disabled={!isAdmin || !hasPermission('settings:update')}
                        type="text"
                        value={localSettings.orcaslicer_api_url ?? ''}
                        onChange={(e) => updateSetting('orcaslicer_api_url', e.target.value)}
                        placeholder="http://localhost:3003"
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <p className="text-xs text-bambu-gray mt-1">
                        {t(
                          'settings.orcaslicerApiUrlDescription',
                          'Empty falls back to the SLICER_API_URL env default.',
                        )}
                      </p>
                    </div>
                    <div>
                      <div className="flex items-center justify-between mb-1">
                        <label className="block text-sm text-bambu-gray">
                          {t('settings.bambuStudioApiUrl', 'BambuStudio API URL')}
                        </label>
                        <SlicerHealthIndicator slicer="bambu_studio" variant="inline" />
                      </div>
                      <input disabled={!isAdmin || !hasPermission('settings:update')}
                        type="text"
                        value={localSettings.bambu_studio_api_url ?? ''}
                        onChange={(e) => updateSetting('bambu_studio_api_url', e.target.value)}
                        placeholder="http://localhost:3001"
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <p className="text-xs text-bambu-gray mt-1">
                        {t(
                          'settings.bambuStudioApiUrlDescription',
                          'Empty falls back to the BAMBU_STUDIO_API_URL env default.',
                        )}
                      </p>
                    </div>
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.slicerStallTimeout', 'Slicer stall timeout (minutes)')}
                      </label>
                      <NumberInput
                        min={1}
                        max={240}
                        value={localSettings.slicer_stall_timeout_minutes ?? 15}
                        onChange={(v) => updateSetting('slicer_stall_timeout_minutes', v)}
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <p className="text-xs text-bambu-gray mt-1">
                        {t(
                          'settings.slicerStallTimeoutDescription',
                          'How long to keep waiting with no progress from the sidecar. This is not a limit on how long a model may take — a heavy model that keeps reporting runs to completion. On a sidecar that does not report progress it applies to total slicing time instead.',
                        )}
                      </p>
                    </div>
                  </>
                )}
              </div>
            </CardContent>
          </Card>

          {(localSettings.use_slicer_api ?? false) && (
            <div id="card-slicer-pipelines">
              <SlicerPipelinesPanel />
            </div>
          )}
        </div>
      )}
      {/* ══════ /SLICING TAB ══════ */}

      {/* ══════ PRINTING TAB ══════ */}
      {activeTab === 'printing' && localSettings && (
      <div className="flex flex-col lg:flex-row gap-4">
        {/* ── Left Column ── */}
        <div className="space-y-4 lg:w-1/2">
          {/* Saved Print Profiles — admin view of every per-(user, model)
              PrintModal toggle preference. Add/edit/delete and copy across
              users so onboarding a new operator can inherit the lead's
              calibrated defaults. */}
          <Card id="card-print-options-prefs">
            <CardHeader>
              <h3 className="text-base font-semibold text-white flex items-center gap-2">
                <Save className="w-4 h-4 text-bambu-green" />
                {t('printOptionsPrefs.cardTitle')}
              </h3>
            </CardHeader>
            <CardContent>
              <PrintOptionsPreferencesPanel />
            </CardContent>
          </Card>

          {/* Locations — its own card, and gated on the permission the
              locations API actually checks. It used to sit INSIDE the archived
              printers card, which put it under printers:delete: anyone who
              could manage places but not retire a printer never saw it. */}
          {hasPermission('printers:update') && (
            <Card id="card-printer-locations">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <MapPin className="w-4 h-4 text-bambu-green" />
                  {t('printers.locations.title')}
                </h3>
              </CardHeader>
              <CardContent>
                <PrinterLocationsCard />
              </CardContent>
            </Card>
          )}

          {/* Tags — beside Locations because they answer the same kind of
              question about a printer, and behind the same gate: the tags API
              checks printers:update too. A place is where a printer stands and
              it has exactly one; a tag is a label and it can carry several,
              which is why these are two cards and not one. */}
          {hasPermission('printers:update') && (
            <Card id="card-printer-tags">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <Tag className="w-4 h-4 text-bambu-green" />
                  {t('printers.tags.title')}
                </h3>
              </CardHeader>
              <CardContent>
                <PrinterTagsCard />
              </CardContent>
            </Card>
          )}

          {/* Archived printers — soft-retired printers, hidden everywhere else.
              Restore (unarchive) or delete permanently. Admin-grade
              (printers:delete), the same gate as the archive action itself. */}
          {hasPermission('printers:delete') && (
            <Card id="card-archived-printers">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <Archive className="w-4 h-4 text-bambu-green" />
                  {t('printers.archive.sectionTitle')}
                </h3>
              </CardHeader>
              <CardContent>
                <ArchivedPrintersPanel />
              </CardContent>
            </Card>
          )}

          {/* Cost Tracking */}
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white">{t('settings.costTracking')}</h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('settings.currency')}</label>
                <Select
                  className="w-full"
                  value={localSettings.currency}
                  onChange={(e) => updateSetting('currency', e.target.value)}
                >
                  {SUPPORTED_CURRENCIES.map((c) => (
                    <option key={c.code} value={c.code}>{c.label}</option>
                  ))}
                </Select>
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.defaultFilamentCost')}
                </label>
                <div className="relative">
                  <span className="absolute left-3 top-1/2 -translate-y-1/2 text-bambu-gray text-sm pointer-events-none">
                    {getCurrencySymbol(localSettings.currency)}
                  </span>
                  <NumberInput
                    step="0.01"
                    min={0}
                    value={localSettings.default_filament_cost}
                    onChange={(v) => updateSetting('default_filament_cost', v)}
                    fallback={0}
                    style={{ paddingLeft: `${Math.max(2, getCurrencySymbol(localSettings.currency).length * 0.6 + 1)}rem` }}
                    className="w-full pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                </div>
              </div>
              <div>
                <label htmlFor="energy-price-source" className="block text-sm text-bambu-gray mb-1">
                  {t('settings.electricityPriceSource')}
                </label>
                <Select
                  id="energy-price-source"
                  className="w-full"
                  value={shownPriceSource}
                  onChange={(e) => choosePriceSource(e.target.value as 'fixed' | 'homeassistant')}
                  disabled={!canEditPriceSource}
                >
                  <option value="fixed">{t('settings.electricityPriceSourceFixed')}</option>
                  <option value="homeassistant">{t('settings.electricityPriceSourceHA')}</option>
                </Select>
              </div>
              {shownPriceSource === 'homeassistant' && (
                <div>
                  <label htmlFor="energy-price-entity" className="block text-sm text-bambu-gray mb-1">
                    {t('settings.electricityPriceEntity')}
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <input
                      id="energy-price-entity"
                      type="text"
                      list="energy-price-entities"
                      value={shownPriceEntity}
                      onChange={(e) => setPriceSourceDraft({ source: 'homeassistant', entity: e.target.value })}
                      onKeyDown={(e) => { if (e.key === 'Enter') applyPriceSensor(); }}
                      placeholder="sensor.electricity_price"
                      disabled={!canEditPriceSource}
                      autoComplete="off"
                      spellCheck={false}
                      className="flex-1 min-w-[12rem] px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none disabled:opacity-60"
                    />
                    <datalist id="energy-price-entities">
                      {(priceSensorEntities ?? []).filter((entity) => entity.domain === 'sensor').map((entity) => (
                        <option key={entity.entity_id} value={entity.entity_id}>
                          {`${entity.friendly_name}${entity.state !== null ? ` — ${entity.state}` : ''}${entity.unit_of_measurement ? ` ${entity.unit_of_measurement}` : ''}`}
                        </option>
                      ))}
                    </datalist>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={applyPriceSensor}
                      disabled={!canEditPriceSource || !priceSourcePending || !priceEntityValid || updateMutation.isPending}
                    >
                      {updateMutation.isPending && priceSourcePending && <Loader2 className="w-4 h-4 animate-spin" />}
                      {updateMutation.isPending && priceSourcePending ? t('settings.electricityPriceReading') : t('settings.electricityPriceApply')}
                    </Button>
                  </div>
                  <p className="text-xs text-bambu-gray mt-1">
                    {localSettings.ha_enabled ? t('settings.electricityPriceEntityHelp') : t('settings.electricityPriceNeedsHA')}
                  </p>
                </div>
              )}
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {savedPriceSource === 'homeassistant' ? t('settings.electricityCostLastRead') : t('settings.electricityCost')}
                </label>
                <div className="relative">
                  <span className="absolute left-3 top-1/2 -translate-y-1/2 text-bambu-gray text-sm pointer-events-none">
                    {getCurrencySymbol(localSettings.currency)}
                  </span>
                  <NumberInput
                    step="0.001"
                    min={0}
                    value={localSettings.energy_cost_per_kwh}
                    onChange={(v) => updateSetting('energy_cost_per_kwh', v)}
                    fallback={0}
                    disabled={savedPriceSource === 'homeassistant'}
                    style={{ paddingLeft: `${Math.max(2, getCurrencySymbol(localSettings.currency).length * 0.6 + 1)}rem` }}
                    className="w-full pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none disabled:opacity-70"
                  />
                </div>
                {savedPriceSource === 'homeassistant' && (
                  <p className="text-xs text-bambu-gray mt-1">{t('settings.electricityCostFromHAHelp')}</p>
                )}
              </div>
            </CardContent>
          </Card>
        </div>

        {/* ── /Left Column ── */}

        {/* ── Right Column ── */}
        <div className="space-y-4 lg:w-1/2">
          {/* Macros */}
          <Card>
            <CardHeader>
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                  <Code className="w-5 h-5 text-amber-600 dark:text-amber-400" />
                  {t('settings.macros')}
                </h2>
                <Button size="sm" onClick={handleOpenAddMacro}>
                  <Plus className="w-4 h-4" />
                  {t('settings.addMacro')}
                </Button>
              </div>
            </CardHeader>
            <CardContent>
              {!macros || macros.length === 0 ? (
                <p className="text-sm text-bambu-gray">{t('settings.macros')} - none configured</p>
              ) : (
                <div className="space-y-2 max-h-[24rem] overflow-y-auto pr-1">
                  {macros.map((macro) => (
                    <div
                      key={macro.id}
                      className="flex items-center justify-between p-3 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary"
                    >
                      <div className="flex items-center gap-3 min-w-0">
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="font-medium text-white text-sm">{macro.name}</span>
                            <span className="text-xs px-1.5 py-0.5 rounded bg-amber-900/40 text-amber-400 border border-amber-800/50">
                              {t(`settings.macroEvents.${macro.event}` as const) || macro.event}
                            </span>
                            {!(macro.printer_models.length === 1 && macro.printer_models[0] === '*') && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-dark-tertiary text-bambu-gray">
                                {macro.printer_models.map(code => macroMeta?.printer_models?.[code] || code).join(', ')}
                              </span>
                            )}
                            {macro.swap_mode_only && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-purple-900/40 text-purple-400 border border-purple-800/50">Swap</span>
                            )}
                            {macro.action_type === 'mqtt_action' && (
                              <span
                                className="text-xs px-1.5 py-0.5 rounded bg-amber-900/40 text-amber-400 border border-amber-800/50"
                                title={[macro.mqtt_action, macro.mqtt_action_param].filter(Boolean).join(': ')}
                              >
                                MQTT
                              </span>
                            )}
                            {macro.trigger_layer != null && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-sky-900/40 text-sky-400 border border-sky-800/50">
                                {t('settings.macroLayerBadge', { layer: macro.trigger_layer })}
                              </span>
                            )}
                            {macro.action_type !== 'mqtt_action' && macro.gcode && <span className="text-xs text-bambu-gray" title="Has G-code"><Code className="w-3 h-3 inline" /></span>}
                            {!macro.is_custom && <span className="text-xs text-bambu-gray" title={t('settings.macroBuiltIn')}><Lock className="w-3 h-3 inline" /></span>}
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center gap-2 flex-shrink-0 ml-3">
                        <Toggle checked={macro.enabled} onChange={(checked) => updateMacroMutation.mutate({ id: macro.id, data: { enabled: checked } })} />
                        <button onClick={() => handleOpenEditMacro(macro)} className="p-1.5 text-bambu-gray hover:text-white transition-colors" title={t('settings.editMacro')}><Pencil className="w-4 h-4" /></button>
                        {macro.is_custom ? (
                          <button onClick={() => setDeleteMacroId(macro.id)} className="p-1.5 text-bambu-gray hover:text-red-600 dark:hover:text-red-400 transition-colors"><Trash2 className="w-4 h-4" /></button>
                        ) : (
                          <span className="p-1.5 text-bambu-dark-tertiary"><Lock className="w-4 h-4" /></span>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          {/* G-code Injection (#422) — per-printer-model start/end snippets
              spliced into plate gcode at print time. Toggle lives in PrintModal;
              this card is the place where operators define the snippets.

              Directly under Macros on purpose: both are "gcode this install
              sends that the slicer did not", and they were a column apart with
              unrelated cards between them. */}
          <Card>
            <CardHeader>
              <h3 className="text-base font-semibold text-white flex items-center gap-2">
                <Code className="w-4 h-4 text-bambu-green" />
                {t('settings.gcodeInjection')}
              </h3>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-xs text-bambu-gray">
                {t('settings.gcodeInjectionDescription')}
              </p>
              {(() => {
                const gcodeSnippets: Record<string, { start_gcode: string; end_gcode: string }> = (() => {
                  try {
                    return localSettings.gcode_snippets ? JSON.parse(localSettings.gcode_snippets) : {};
                  } catch {
                    return {};
                  }
                })();
                const printerModels = [...new Set((printers || []).filter((p) => p.model).map((p) => p.model as string))].sort();

                const updateSnippet = (model: string, field: 'start_gcode' | 'end_gcode', value: string) => {
                  const updated = { ...gcodeSnippets };
                  if (!updated[model]) {
                    updated[model] = { start_gcode: '', end_gcode: '' };
                  }
                  updated[model][field] = value;
                  if (!updated[model].start_gcode && !updated[model].end_gcode) {
                    delete updated[model];
                  }
                  const newValue = Object.keys(updated).length > 0 ? JSON.stringify(updated) : '';
                  setLocalSettings(prev => prev ? { ...prev, gcode_snippets: newValue } : null);
                };

                const saveGcodeSnippets = () => {
                  if (localSettings.gcode_snippets !== settings?.gcode_snippets) {
                    updateMutation.mutate({ gcode_snippets: localSettings.gcode_snippets });
                  }
                };

                if (printerModels.length === 0) {
                  return (
                    <p className="text-sm text-bambu-gray italic">
                      {t('settings.gcodeInjectionNoPrinters')}
                    </p>
                  );
                }

                return printerModels.map((model) => {
                  const snippet = gcodeSnippets[model] || { start_gcode: '', end_gcode: '' };
                  const hasContent = !!(snippet.start_gcode || snippet.end_gcode);
                  return (
                    <details
                      key={model}
                      open={hasContent}
                      className="border border-bambu-dark-tertiary rounded-lg px-3 py-2 group"
                    >
                      <summary className="cursor-pointer flex items-center gap-2 list-none">
                        <ChevronDown className="w-4 h-4 text-bambu-gray transition-transform group-open:rotate-180" />
                        <h4 className="text-sm font-medium text-white">{model}</h4>
                        {hasContent && (
                          <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-green/20 text-bambu-green">
                            {t('settings.gcodeConfigured')}
                          </span>
                        )}
                      </summary>
                      <div className="space-y-2 mt-2">
                        <div>
                          <label className="block text-xs text-bambu-gray mb-1">
                            {t('settings.gcodeStartLabel')}
                          </label>
                          <textarea
                            value={snippet.start_gcode}
                            onChange={(e) => updateSnippet(model, 'start_gcode', e.target.value)}
                            onBlur={saveGcodeSnippets}
                            placeholder={t('settings.gcodeStartPlaceholder')}
                            rows={3}
                            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-xs font-mono focus:outline-none focus:border-bambu-green resize-y"
                          />
                        </div>
                        <div>
                          <label className="block text-xs text-bambu-gray mb-1">
                            {t('settings.gcodeEndLabel')}
                          </label>
                          <textarea
                            value={snippet.end_gcode}
                            onChange={(e) => updateSnippet(model, 'end_gcode', e.target.value)}
                            onBlur={saveGcodeSnippets}
                            placeholder={t('settings.gcodeEndPlaceholder')}
                            rows={3}
                            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-xs font-mono focus:outline-none focus:border-bambu-green resize-y"
                          />
                        </div>
                      </div>
                    </details>
                  );
                });
              })()}
            </CardContent>
          </Card>

          {/* Queue & Scheduling */}
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Calendar className="w-5 h-5 text-bambu-green" />
                {t('settings.queueAndScheduling')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Staggered Start */}
              <div className="space-y-3">
                <div className="flex items-center gap-2 text-white">
                  <Zap className="w-4 h-4 text-yellow-600 dark:text-yellow-400" />
                  <span className="font-medium">{t('settings.staggeredStart')}</span>
                </div>
                <p className="text-xs text-bambu-gray">
                  {t('settings.staggeredStartDescription')}
                </p>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">
                      {t('settings.staggerEnabled')}
                    </label>
                    <p className="text-xs text-bambu-gray mt-0.5">
                      {t('settings.staggerEnabledDescription')}
                    </p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.stagger_enabled ?? false}
                      onChange={(e) => updateSetting('stagger_enabled', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                {localSettings.stagger_enabled && (
                  <>
                    <div className="flex items-center justify-between">
                      <div>
                        <label className="block text-sm text-white">
                          {t(staggerSplitOn ? 'settings.staggerConcurrentPerGroup' : 'settings.staggerConcurrent')}
                        </label>
                        <p className="text-xs text-bambu-gray mt-0.5">
                          {t(staggerSplitOn ? 'settings.staggerConcurrentPerGroupDescription' : 'settings.staggerConcurrentDescription')}
                        </p>
                      </div>
                      <NumberInput
                        min={1}
                        max={50}
                        step="1"
                        value={localSettings.stagger_concurrent ?? 2}
                        onChange={(v) => updateSetting('stagger_concurrent', v)}
                        integer
                        fallback={2}
                        className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                      />
                    </div>
                    <div className="flex items-center justify-between">
                      <div>
                        <label className="block text-sm text-white">
                          {t('settings.staggerInterval')}
                        </label>
                        <p className="text-xs text-bambu-gray mt-0.5">
                          {t('settings.staggerIntervalDescription')}
                        </p>
                      </div>
                      {/* ⚠️ 0 is a real value here — cap the concurrent starts (and wait
                          for the bed, if that is on) but add no delay on top. The old
                          `parseInt(...) || 5` could never store it: 0 is falsy, so typing
                          zero silently became five. */}
                      <NumberInput
                        min={0}
                        max={60}
                        step="1"
                        value={localSettings.stagger_interval_minutes ?? 5}
                        onChange={(v) => updateSetting('stagger_interval_minutes', v)}
                        integer
                        fallback={5}
                        className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                      />
                    </div>
                    <div className="flex items-center justify-between">
                      <div>
                        <label className="block text-sm text-white">
                          {t('settings.staggerWaitForBed')}
                        </label>
                        <p className="text-xs text-bambu-gray mt-0.5">
                          {t('settings.staggerWaitForBedDescription')}
                        </p>
                      </div>
                      <label className="relative inline-flex items-center cursor-pointer">
                        <input
                          type="checkbox"
                          checked={localSettings.stagger_wait_for_bed ?? true}
                          onChange={(e) => updateSetting('stagger_wait_for_bed', e.target.checked)}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                    </div>

                    {/* Strict mode for direct dispatches — block Print Now if no slot */}
                    <div className="flex items-center justify-between">
                      <div>
                        <label className="block text-sm text-white">
                          {t('settings.staggerStrictForDirect')}
                        </label>
                        <p className="text-xs text-bambu-gray mt-0.5">
                          {t('settings.staggerStrictForDirectDescription')}
                        </p>
                      </div>
                      <label className="relative inline-flex items-center cursor-pointer">
                        <input
                          type="checkbox"
                          checked={localSettings.stagger_strict_for_direct_dispatch ?? false}
                          onChange={(e) => updateSetting('stagger_strict_for_direct_dispatch', e.target.checked)}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                    </div>

                    <StaggerGroupPickers
                      byTags={localSettings.stagger_split_by_tags ?? false}
                      tagIds={localSettings.stagger_group_tag_ids ?? '[]'}
                      tagLimits={localSettings.stagger_tag_limits ?? '{}'}
                      byLocation={localSettings.stagger_split_by_location ?? false}
                      locationIds={localSettings.stagger_group_location_ids ?? '[]'}
                      locationLimits={localSettings.stagger_location_limits ?? '{}'}
                      globalCap={localSettings.stagger_concurrent ?? 2}
                      onChange={(key, value) => updateSetting(key, value)}
                    />
                  </>
                )}
              </div>

              {/* ETA forecast allowances (vault 60-specs/farm-forecast-v2-spec 7).
                  Stagger, preheat and each printer's plate-clear setting are read
                  from their own places; these two are the only figures the
                  forecast cannot read anywhere else. */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 text-white">
                  <Clock className="w-4 h-4 text-bambu-green" />
                  <span className="font-medium">{t('settings.etaForecastTitle')}</span>
                </div>
                <p className="text-xs text-bambu-gray">{t('settings.etaForecastDescription')}</p>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.etaUploadSeconds')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.etaUploadSecondsDescription')}</p>
                  </div>
                  {/* 0 is a real value here: no allowance at all. */}
                  <NumberInput
                    min={0}
                    max={3600}
                    step="10"
                    value={localSettings.forecast_upload_seconds ?? 120}
                    onChange={(v) => updateSetting('forecast_upload_seconds', v)}
                    integer
                    fallback={120}
                    className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                  />
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.etaPlateClearMinutes')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.etaPlateClearMinutesDescription')}</p>
                  </div>
                  <NumberInput
                    min={0}
                    max={1440}
                    step="1"
                    value={localSettings.forecast_plate_clear_minutes ?? 10}
                    onChange={(v) => updateSetting('forecast_plate_clear_minutes', v)}
                    integer
                    fallback={10}
                    className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                  />
                </div>
              </div>

              <div className="space-y-3 border-t border-bambu-dark-tertiary pt-4">
                <label className="flex items-center gap-2 text-sm text-white">
                  <input type="checkbox" checked={localSettings.forecast_operator_absence_enabled ?? false}
                    onChange={(e) => updateSetting('forecast_operator_absence_enabled', e.target.checked)} />
                  {t('settings.operatorAbsenceTitle')}
                </label>
                <p className="text-xs text-bambu-gray">{t('settings.operatorAbsenceDescription')}</p>
                <fieldset disabled={!localSettings.forecast_operator_absence_enabled} className="grid grid-cols-1 sm:grid-cols-3 gap-3 disabled:opacity-60">
                  <label className="text-sm text-white">{t('settings.operatorAbsenceStart')}
                    <input type="time" value={localSettings.forecast_operator_absence_start ?? '23:00'}
                      onChange={(e) => updateSetting('forecast_operator_absence_start', e.target.value)}
                      className="mt-1 w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-white" />
                  </label>
                  <label className="text-sm text-white">{t('settings.operatorAbsenceEnd')}
                    <input type="time" value={localSettings.forecast_operator_absence_end ?? '08:00'}
                      onChange={(e) => updateSetting('forecast_operator_absence_end', e.target.value)}
                      className="mt-1 w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-white" />
                  </label>
                  <label className="text-sm text-white">{t('settings.operatorTimezone')}
                    <input type="text" value={localSettings.forecast_operator_timezone ?? 'UTC'} placeholder="Europe/Kyiv"
                      onChange={(e) => updateSetting('forecast_operator_timezone', e.target.value)}
                      className="mt-1 w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-white" />
                  </label>
                </fieldset>
              </div>

              {/* Auto-queue routing (SJF) */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 text-white">
                  <Sparkles className="w-4 h-4 text-bambu-green" />
                  <span className="font-medium">{t('settings.autoQueueRouting')}</span>
                </div>
                <p className="text-xs text-bambu-gray">{t('settings.autoQueueRoutingDescription')}</p>
                <label className="flex items-start justify-between gap-4 min-h-11 cursor-pointer py-2">
                  <span className="min-w-0">
                    <span className="block text-sm text-white">{t('settings.autoQueueReturnFailed')}</span>
                    <span id="auto-queue-return-help" className="block text-xs text-bambu-gray mt-1">{t('settings.autoQueueReturnFailedDescription')}</span>
                  </span>
                  <input type="checkbox" className="w-5 h-5 mt-1 shrink-0 accent-bambu-green"
                    aria-describedby="auto-queue-return-help"
                    checked={localSettings.auto_queue_return_failed ?? false}
                    onChange={(e) => updateSetting('auto_queue_return_failed', e.target.checked)} />
                </label>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.queueShortestFirst')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.queueShortestFirstDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.queue_shortest_first ?? false}
                      onChange={(e) => updateSetting('queue_shortest_first', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.autoQueueRebalance')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.autoQueueRebalanceDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.auto_queue_rebalance_models ?? false}
                      onChange={(e) => updateSetting('auto_queue_rebalance_models', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.autoQueueCompatibleModels')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.autoQueueCompatibleModelsDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.auto_queue_compatible_models ?? false}
                      onChange={(e) => updateSetting('auto_queue_compatible_models', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.autoOrderForBatches')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.autoOrderForBatchesDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.auto_order_for_batches ?? false}
                      onChange={(e) => updateSetting('auto_order_for_batches', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">{t('settings.defaultForceColorMatch')}</label>
                    <p className="text-xs text-bambu-gray mt-0.5">{t('settings.defaultForceColorMatchDescription')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.default_force_color_match ?? false}
                      aria-label={t('settings.defaultForceColorMatch')}
                      onChange={(e) => updateSetting('default_force_color_match', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
              </div>

              {/* The AutoQueue printer order (C01, upstream #2915) */}
              <div id="settings-dispatch-order" className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 text-white">
                  <ListOrdered className="w-4 h-4 text-bambu-green" />
                  <span className="font-medium">{t('settings.dispatchOrderTitle')}</span>
                </div>
                <p className="text-xs text-bambu-gray">{t('settings.dispatchOrderDescription')}</p>
                <div className="w-full sm:w-1/2">
                  <label htmlFor="model_dispatch_order" className="block text-sm text-white mb-1">
                    {t('settings.dispatchOrderLabel')}
                  </label>
                  <Select
                    id="model_dispatch_order"
                    className="w-full"
                    aria-describedby="model-dispatch-order-help"
                    value={localSettings.model_dispatch_order ?? 'fewest_hours'}
                    onChange={(e) => updateSetting('model_dispatch_order', e.target.value as ModelDispatchOrder)}
                  >
                    <option value="fewest_hours">{t('settings.dispatchOrderFewestHours')}</option>
                    <option value="most_hours">{t('settings.dispatchOrderMostHours')}</option>
                    <option value="least_recently_used">{t('settings.dispatchOrderLeastRecentlyUsed')}</option>
                    <option value="priority">{t('settings.dispatchOrderPriority')}</option>
                  </Select>
                </div>
                <p id="model-dispatch-order-help" className="text-xs text-bambu-gray">{t('settings.dispatchOrderHelp')}</p>
              </div>

              {/* Per-Printer Mapping Default (Print Modal) */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 text-white">
                  <Printer className="w-4 h-4 text-bambu-green" />
                  <span className="font-medium">{t('settings.printModal')}</span>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">
                      {t('settings.expandCustomMapping')}
                    </label>
                    <p className="text-xs text-bambu-gray mt-0.5">
                      {t('settings.expandCustomMappingDescription')}
                    </p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.per_printer_mapping_expanded ?? false}
                      onChange={(e) => updateSetting('per_printer_mapping_expanded', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
              </div>

              {/* Bed Cooled Threshold */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between">
                  <div>
                    <label className="block text-sm text-white">
                      {t('settings.bedCooledThreshold')}
                    </label>
                  </div>
                  <div className="flex items-center gap-1">
                    <NumberInput
                      min={20}
                      max={80}
                      step={1}
                      value={localSettings.bed_cooled_threshold ?? 35}
                      onChange={(v) => updateSetting('bed_cooled_threshold', v)}
                      className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                    />
                    <span className="text-bambu-gray">°C</span>
                  </div>
                </div>
              </div>

              {/* Lead time of the “Pause coming up” event */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <label htmlFor="pause-warning-minutes" className="block text-sm text-white">
                      {t('settings.pauseWarningMinutes')}
                    </label>
                    <p className="text-xs text-bambu-gray mt-1">{t('settings.pauseWarningMinutesHelp')}</p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <NumberInput
                      id="pause-warning-minutes"
                      min={0}
                      max={120}
                      step={1}
                      value={localSettings.pause_warning_minutes ?? 5}
                      onChange={(v) => updateSetting('pause_warning_minutes', Math.round(v))}
                      fallback={0}
                      className="w-20 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                    />
                    <span className="text-bambu-gray">{t('settings.pauseWarningMinutesUnit')}</span>
                  </div>
                </div>
              </div>

              {/* How long a completed print may stay unchecked before its one reminder */}
              <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <label htmlFor="outcome-reminder-minutes" className="block text-sm text-white">
                      {t('settings.outcomeReminderMinutes')}
                    </label>
                    <p className="text-xs text-bambu-gray mt-1">{t('settings.outcomeReminderMinutesHelp')}</p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <NumberInput
                      id="outcome-reminder-minutes"
                      min={5}
                      max={10080}
                      step={5}
                      value={localSettings.outcome_reminder_after_minutes ?? 60}
                      onChange={(v) => updateSetting('outcome_reminder_after_minutes', Math.round(v))}
                      fallback={60}
                      className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                    />
                    <span className="text-bambu-gray">{t('settings.pauseWarningMinutesUnit')}</span>
                  </div>
                </div>
              </div>
            </CardContent>
          </Card>

          {/* Preheat & Heat Soak (#1468) — bed/chamber warm-up + soak before
              each queued print. Master toggle + per-filament chamber targets;
              the per-item override lives in the Print modal. */}
          <Card id="card-preheat">
            <CardHeader>
              <h3 className="text-base font-semibold text-white flex items-center gap-2">
                <Flame className="w-4 h-4 text-amber-600 dark:text-amber-400" />
                {t('settings.preheatTitle')}
              </h3>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-xs text-bambu-gray">
                {t('settings.preheatDescription')}
              </p>
              <div className="flex items-center justify-between">
                <div className="flex-1 mr-4">
                  <p className="text-sm text-white">
                    {t('settings.preheatEnabled')}
                  </p>
                  <p className="text-xs text-bambu-gray mt-0.5">
                    {t('settings.preheatEnabledDesc')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.preheat_enabled ?? false}
                    onChange={(e) => updateSetting('preheat_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                <div>
                  <label className="block text-xs text-bambu-gray mb-1">
                    {t('settings.preheatMaxWait')}
                  </label>
                  <NumberInput
                    min={60}
                    max={3600}
                    value={localSettings.preheat_max_wait_seconds ?? 900}
                    onChange={(v) => updateSetting('preheat_max_wait_seconds', v)}
                    integer
                    fallback={900}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green disabled:opacity-50"
                    disabled={!(localSettings.preheat_enabled ?? false)}
                  />
                  <p className="text-xs text-bambu-gray mt-1">
                    {t('settings.preheatMaxWaitHelp')}
                  </p>
                </div>
                <div>
                  <label className="block text-xs text-bambu-gray mb-1">
                    {t('settings.preheatSoak')}
                  </label>
                  <NumberInput
                    min={0}
                    max={1800}
                    value={localSettings.preheat_soak_seconds ?? 300}
                    onChange={(v) => updateSetting('preheat_soak_seconds', v)}
                    integer
                    fallback={0}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green disabled:opacity-50"
                    disabled={!(localSettings.preheat_enabled ?? false)}
                  />
                  <p className="text-xs text-bambu-gray mt-1">
                    {t('settings.preheatSoakHelp')}
                  </p>
                </div>
              </div>
              {/* Per-filament chamber target editor (#1468) */}
              <div className="pt-2 border-t border-bambu-dark-tertiary/50">
                <div className="flex items-center justify-between mb-1">
                  <label className="text-sm text-white">
                    {t('settings.preheatFilamentTargetsLabel')}
                  </label>
                  <button
                    type="button"
                    onClick={() => updateSetting('preheat_filament_targets', '')}
                    title={t('settings.preheatFilamentTargetsReset')}
                    className="text-bambu-gray hover:text-white transition-colors p-1 rounded hover:bg-bambu-dark-tertiary"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                  </button>
                </div>
                <p className="text-xs text-bambu-gray mb-2">
                  {t('settings.preheatFilamentTargetsHint')}
                </p>
                <PreheatFilamentTargetsEditor
                  value={localSettings.preheat_filament_targets ?? ''}
                  onChange={(v) => updateSetting('preheat_filament_targets', v)}
                  disabled={!(localSettings.preheat_enabled ?? false)}
                />
              </div>
              <p className="text-xs text-bambu-gray pt-1 border-t border-bambu-dark-tertiary/50">
                <span className="font-medium text-bambu-gray/90">{t('settings.preheatHardwareTitle')}</span>{' '}
                {t('settings.preheatHardwareDetail')}
              </p>
            </CardContent>
          </Card>

        </div>
        {/* ── /Right Column ── */}
      </div>
      )}
      {/* ══════ /PRINTING TAB ══════ */}

      {/* ══════ NETWORK TAB ══════ */}
      {activeTab === 'wled' && canManageWled && <WLEDSettings />}

      {activeTab === 'network' && localSettings && (
      <div className="flex flex-col lg:flex-row gap-4">
        {/* Left Column - External URL & FTP Retry */}
        <div className="flex-1 lg:max-w-xl space-y-4">
          {/* The installation's Manyfold connection (a model source) */}
          <ManyfoldConnectionCard />
          {/* External URL */}
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Globe className="w-5 h-5 text-blue-600 dark:text-blue-400" />
                {t('settings.externalUrl')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.externalUrlDescription')}
              </p>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.bamdudeUrl')}
                </label>
                <input disabled={!isAdmin || !hasPermission('settings:update')}
                  type="text"
                  value={localSettings.external_url ?? ''}
                  onChange={(e) => updateSetting('external_url', e.target.value)}
                  placeholder="http://192.168.1.100:8000"
                  className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                />
                <p className="text-xs text-bambu-gray mt-1">
                  {t('settings.externalUrlHint')}
                </p>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <RefreshCw className="w-5 h-5 text-blue-600 dark:text-blue-400" />
                {t('settings.ftpRetry')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.ftpRetryDescription')}
              </p>

              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.enableRetry')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.autoRetryDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.ftp_retry_enabled ?? true}
                    onChange={(e) => updateSetting('ftp_retry_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              {localSettings.ftp_retry_enabled && (
                <div className="space-y-4 pt-2 border-t border-bambu-dark-tertiary">
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.retryAttempts')}
                    </label>
                    <Select
                      className="w-44"
                      value={localSettings.ftp_retry_count ?? 3}
                      onChange={(e) => updateSetting('ftp_retry_count', parseInt(e.target.value))}
                    >
                      {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(n => (
                        <option key={n} value={n}>{t('settings.time', { count: n })}</option>
                      ))}
                    </Select>
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.retryDelay')}
                    </label>
                    <Select
                      className="w-44"
                      value={localSettings.ftp_retry_delay ?? 2}
                      onChange={(e) => updateSetting('ftp_retry_delay', parseInt(e.target.value))}
                    >
                      {[1, 2, 3, 5, 10, 15, 20, 30].map(n => (
                        <option key={n} value={n}>{t('settings.second', { count: n })}</option>
                      ))}
                    </Select>
                  </div>
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.connectionTimeout')}
                    </label>
                    <Select
                      className="w-44"
                      value={localSettings.ftp_timeout ?? 30}
                      onChange={(e) => updateSetting('ftp_timeout', parseInt(e.target.value))}
                    >
                      {[10, 15, 20, 30, 45, 60, 90, 120, 180, 300].map(n => (
                        <option key={n} value={n}>{t('settings.nSeconds', { count: n })}</option>
                      ))}
                    </Select>
                    <p className="text-xs text-bambu-gray mt-1">
                      {t('settings.increaseForWeakWifi')}
                    </p>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

        </div>

        {/* Right Column - Home Assistant & MQTT Publishing */}
        <div className="flex-1 lg:max-w-xl space-y-4">
          {/* Home Assistant Integration */}
          <Card>
            <CardHeader>
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                  <Home className="w-5 h-5 text-bambu-green" />
                  {t('settings.homeAssistant')}
                </h2>
                {localSettings.ha_enabled && haTestResult && (
                  <div className="flex items-center gap-2">
                    <span className={`w-2.5 h-2.5 rounded-full ${haTestResult.success ? 'bg-green-400' : 'bg-red-400'}`} />
                    <span className={`text-sm ${haTestResult.success ? 'text-green-700 dark:text-green-400' : 'text-red-700 dark:text-red-400'}`}>
                      {haTestResult.success ? t('settings.connected') : t('settings.disconnected')}
                    </span>
                  </div>
                )}
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.homeAssistantFullDescription')}
              </p>

              <div className="flex items-center justify-between">
                <div className="flex-1">
                  <p className="text-white">{t('settings.enableHomeAssistant')}</p>
                  <p className="text-xs text-bambu-gray">{t('settings.homeAssistantDescription')}</p>
                  {localSettings.ha_env_managed && (
                    <div className="flex items-center gap-1 mt-1">
                      <Lock className="w-3 h-3 text-bambu-green" />
                      <span className="text-xs text-bambu-green">
                        {t('settings.autoEnabledViaEnv')}
                      </span>
                    </div>
                  )}
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.ha_enabled ?? false}
                    onChange={(e) => updateSetting('ha_enabled', e.target.checked)}
                    disabled={!isAdmin || !hasPermission('settings:update') || (localSettings.ha_env_managed)}
                    className="sr-only peer"
                  />
                  <div className={`w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green ${
                    localSettings.ha_env_managed ? 'opacity-60 cursor-not-allowed' : ''
                  }`}></div>
                </label>
              </div>

              {(localSettings.ha_enabled || localSettings.ha_token_configured || localSettings.ha_url_configured || isAdmin) && (
                <>
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.homeAssistantUrl')}
                      {localSettings.ha_url_from_env && (
                        <span className="ml-2 text-xs text-bambu-green">
                          {t('settings.environmentManagedLabel')}
                        </span>
                      )}
                    </label>
                    <div className="relative">
                      {localSettings.ha_url_opaque ? <SecretInput value={localSettings.ha_url ?? ''} action={secretActions.ha_url}
                        configured onActionChange={action => setSecretActions(previous => ({ ...previous, ha_url: action }))}
                        onChange={value => updateSetting('ha_url', value)}
                        disabled={!isAdmin || !hasPermission('settings:update') || localSettings.ha_url_from_env} /> : <input
                        type="text"
                        value={localSettings.ha_url ?? ''}
                        onChange={(e) => updateSetting('ha_url', e.target.value)}
                        placeholder="http://192.168.1.100:8123"
                        disabled={!isAdmin || !hasPermission('settings:update') || (localSettings.ha_url_from_env)}
                        className={`w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none ${
                          localSettings.ha_url_from_env ? 'opacity-60 cursor-not-allowed' : ''
                        }`}
                      />}
                      {localSettings.ha_url_from_env && (
                        <Lock className="absolute right-3 top-2.5 w-4 h-4 text-bambu-gray" />
                      )}
                    </div>
                    {localSettings.ha_url_from_env && (
                      <p className="text-xs text-bambu-gray mt-1">
                        {t('settings.urlFromEnvReadOnly')}
                      </p>
                    )}
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.longLivedAccessToken')}
                      {localSettings.ha_token_from_env && (
                        <span className="ml-2 text-xs text-bambu-green">
                          {t('settings.environmentManagedLabel')}
                        </span>
                      )}
                    </label>
                    <div className="relative">
                      <SecretInput value={localSettings.ha_token ?? ''} action={secretActions.ha_token}
                        configured={localSettings.ha_token_configured}
                        onChange={value => updateSetting('ha_token', value)}
                        onActionChange={action => setSecretActions(previous => ({ ...previous, ha_token: action }))}
                        disabled={!isAdmin || !hasPermission('settings:update') || (localSettings.ha_token_from_env)}
                      />
                      {localSettings.ha_token_from_env && (
                        <Lock className="absolute right-3 top-2.5 w-4 h-4 text-bambu-gray" />
                      )}
                    </div>
                    {localSettings.ha_token_from_env ? (
                      <p className="text-xs text-bambu-gray mt-1">
                        {t('settings.tokenFromEnvReadOnly')}
                      </p>
                    ) : (
                      <p className="text-xs text-bambu-gray mt-1">
                        {t('settings.haTokenHint')}
                      </p>
                    )}
                  </div>

                  {(localSettings.ha_url || localSettings.ha_url_configured) && (localSettings.ha_token || localSettings.ha_token_configured) && (
                    <div className="pt-2 border-t border-bambu-dark-tertiary">
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={haTestLoading}
                        onClick={async () => {
                          setHaTestLoading(true);
                          setHaTestResult(null);
                          try {
                            const draft = haConnectionDraft();
                            const result = await api.testHAConnection(draft.ha_url, draft.ha_token, draft.secret_actions);
                            setHaTestResult(result);
                          } catch (e) {
                            setHaTestResult({ success: false, message: null, error: e instanceof Error ? e.message : t('common.unknownError') });
                          } finally {
                            setHaTestLoading(false);
                          }
                        }}
                      >
                        {haTestLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Wifi className="w-4 h-4" />}
                        {t('settings.testConnection')}
                      </Button>
                    </div>
                  )}
                  <div className="space-y-2 pt-2 border-t border-bambu-dark-tertiary">
                    <Button onClick={() => saveHAConnection.mutate(haConnectionDraft())}
                      disabled={!isAdmin || !hasPermission('settings:update') || !haConnectionChanged || saveHAConnection.isPending}>
                      {t('settings.credentials.saveConnection')}
                    </Button>
                    <p className="text-xs text-bambu-gray">{t('settings.credentials.draftHint')}</p>
                  </div>
                </>
              )}
            </CardContent>
          </Card>

          {/* MQTT Publishing */}
          <Card>
            <CardHeader>
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                  <Wifi className="w-5 h-5 text-blue-600 dark:text-blue-400" />
                  {t('settings.mqttPublishing')}
                </h2>
                {mqttStatus?.enabled && (
                  <div className="flex items-center gap-2">
                    <span className={`w-2.5 h-2.5 rounded-full ${mqttStatus.connected ? 'bg-green-400' : 'bg-red-400'}`} />
                    <span className={`text-sm ${mqttStatus.connected ? 'text-green-700 dark:text-green-400' : 'text-red-700 dark:text-red-400'}`}>
                      {mqttStatus.connected ? t('settings.connected') : t('settings.disconnected')}
                    </span>
                  </div>
                )}
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.mqttDescription')}
              </p>

              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.enableMqtt')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.mqttEnableDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input disabled={!isAdmin || !hasPermission('settings:update')}
                    type="checkbox"
                    checked={localSettings.mqtt_enabled ?? false}
                    onChange={(e) => updateSetting('mqtt_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              {(localSettings.mqtt_enabled || localSettings.mqtt_password_configured) && (
                <div className="space-y-4 pt-2 border-t border-bambu-dark-tertiary">
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.brokerHostname')}
                    </label>
                    <input disabled={!isAdmin || !hasPermission('settings:update')}
                      type="text"
                      value={localSettings.mqtt_broker ?? ''}
                      onChange={(e) => updateSetting('mqtt_broker', e.target.value)}
                      placeholder="mqtt.example.com or 192.168.1.100"
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                  </div>

                  <div className="flex items-end gap-4">
                    <div className="flex-1">
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.port')}
                      </label>
                      <NumberInput disabled={!isAdmin || !hasPermission('settings:update')}
                        min={1}
                        max={65535}
                        value={localSettings.mqtt_port ?? 1883}
                        onChange={(v) => updateSetting('mqtt_port', v)}
                        integer
                        fallback={1883}
                        className="accent-bambu-green w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                    </div>
                    <div className="flex items-center gap-3 pb-2">
                      <label className="relative inline-flex items-center cursor-pointer">
                        <input disabled={!isAdmin || !hasPermission('settings:update')}
                          type="checkbox"
                          checked={localSettings.mqtt_use_tls ?? false}
                          onChange={(e) => {
                            const useTls = e.target.checked;
                            updateSetting('mqtt_use_tls', useTls);
                            // Auto-populate port based on TLS selection
                            const currentPort = localSettings.mqtt_port ?? 1883;
                            if (useTls && currentPort === 1883) {
                              updateSetting('mqtt_port', 8883);
                            } else if (!useTls && currentPort === 8883) {
                              updateSetting('mqtt_port', 1883);
                            }
                          }}
                          className="sr-only peer"
                        />
                        <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                      </label>
                      <span className="text-white text-sm">{t('settings.useTls')}</span>
                    </div>
                  </div>
                  {(localSettings.mqtt_use_tls ?? false) && (
                    <div>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input disabled={!isAdmin || !hasPermission('settings:update')}
                          type="checkbox"
                          checked={localSettings.mqtt_tls_verify ?? false}
                          onChange={(e) => updateSetting('mqtt_tls_verify', e.target.checked)}
                          className="accent-bambu-green w-4 h-4"
                        />
                        <span className="text-white text-sm">{t('settings.mqttTlsVerify')}</span>
                      </label>
                      <p className="text-xs text-bambu-gray mt-1">{t('settings.mqttTlsVerifyHint')}</p>
                    </div>
                  )}

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.usernameOptional')}
                    </label>
                    <input disabled={!isAdmin || !hasPermission('settings:update')}
                      type="text"
                      value={localSettings.mqtt_username ?? ''}
                      onChange={(e) => updateSetting('mqtt_username', e.target.value)}
                      placeholder={t('settings.leaveEmptyForAnonymous')}
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.passwordOptional')}
                    </label>
                    <SecretInput disabled={!isAdmin || !hasPermission('settings:update') || saveManualConnection.isPending}
                      value={localSettings.mqtt_password ?? ''} action={secretActions.mqtt_password}
                      configured={localSettings.mqtt_password_configured}
                      onChange={value => updateSetting('mqtt_password', value)}
                      onActionChange={action => setSecretActions(previous => ({ ...previous, mqtt_password: action }))} />
                  </div>

                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.topicPrefix')}
                    </label>
                    <input disabled={!isAdmin || !hasPermission('settings:update')}
                      type="text"
                      value={localSettings.mqtt_topic_prefix ?? 'bamdude'}
                      onChange={(e) => updateSetting('mqtt_topic_prefix', e.target.value)}
                      placeholder="bamdude"
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                    <p className="text-xs text-bambu-gray mt-1">
                      {t('settings.topicPrefixHint', { prefix: localSettings.mqtt_topic_prefix || 'bamdude' })}
                    </p>
                  </div>

                  {/* Connection Info */}
                  {mqttStatus && (
                    <div className="pt-3 mt-3 border-t border-bambu-dark-tertiary">
                      <div className="flex items-center gap-2 text-sm">
                        <span className={`w-2 h-2 rounded-full ${mqttStatus.connected ? 'bg-green-400' : 'bg-red-400'}`} />
                        <span className="text-bambu-gray">
                          {mqttStatus.connected ? (
                            <>{t('settings.mqttConnectedTo')} <span className="text-white">{mqttStatus.broker}:{mqttStatus.port}</span></>
                          ) : (
                            t('settings.spoolmanDisconnected')
                          )}
                        </span>
                      </div>
                    </div>
                  )}
                </div>
              )}
              {mqttNeedsReplacement && <p className="text-sm text-amber-400">{t('settings.credentials.destinationChanged')}</p>}
              <Button onClick={() => saveManualConnection.mutate({ kind: 'mqtt', draft: manualConnectionDraft('mqtt') })}
                disabled={!isAdmin || !hasPermission('settings:update') || !mqttConnectionChanged || mqttNeedsReplacement || invalidReplacement('mqtt_password') || saveManualConnection.isPending}>
                {t('settings.credentials.saveConnection')}
              </Button>
            </CardContent>
          </Card>
        </div>

        {/* Third Column - Prometheus Metrics */}
        <div className="flex-1 lg:max-w-md space-y-4">
          <Card>
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <TrendingUp className="w-5 h-5 text-orange-600 dark:text-orange-400" />
                {t('settings.prometheusMetrics')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-sm text-bambu-gray">
                {t('settings.prometheusEndpointDescription')}
              </p>

              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.enableMetricsEndpoint')}</p>
                  <p className="text-xs text-bambu-gray">{t('settings.prometheusDescription')}</p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input disabled={!isAdmin || !hasPermission('settings:update')}
                    type="checkbox"
                    checked={localSettings.prometheus_enabled ?? false}
                    onChange={(e) => updateSetting('prometheus_enabled', e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>

              {(localSettings.prometheus_enabled || localSettings.prometheus_token_configured) && (
                <div className="space-y-4 pt-2 border-t border-bambu-dark-tertiary">
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.credentials.metricsToken')}
                    </label>
                    <SecretInput disabled={!isAdmin || !hasPermission('settings:update') || saveManualConnection.isPending}
                      value={localSettings.prometheus_token ?? ''} action={secretActions.prometheus_token}
                      configured={localSettings.prometheus_token_configured}
                      onChange={value => updateSetting('prometheus_token', value)}
                      onActionChange={action => setSecretActions(previous => ({ ...previous, prometheus_token: action }))} />
                    <p className="text-xs text-bambu-gray mt-1">
                      {t('settings.credentials.metricsTokenRequired')}
                    </p>
                  </div>

                  <div className="pt-2 border-t border-bambu-dark-tertiary">
                    <p className="text-sm text-white mb-2">{t('settings.availableMetrics')}</p>
                    <div className="text-xs text-bambu-gray space-y-1">
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_printer_connected</code> - {t('settings.metricsConnectionStatus')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_printer_state</code> - {t('settings.metricsPrinterState')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_print_progress</code> - {t('settings.metricsPrintProgress')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_bed_temp_celsius</code> - {t('settings.metricsBedTemp')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_nozzle_temp_celsius</code> - {t('settings.metricsNozzleTemp')}</p>
                      <p><code className="text-orange-700 dark:text-orange-400">bamdude_prints_total</code> - {t('settings.metricsPrintsTotal')}</p>
                      <p className="text-bambu-gray/70 italic">{t('settings.metricsMore')}</p>
                    </div>
                  </div>
                </div>
              )}
              {localSettings.prometheus_enabled && !prometheusHasToken && <p className="text-sm text-amber-400">{t('settings.credentials.metricsTokenRequired')}</p>}
              <Button onClick={() => saveManualConnection.mutate({ kind: 'prometheus', draft: manualConnectionDraft('prometheus') })}
                disabled={!isAdmin || !hasPermission('settings:update') || !prometheusConnectionChanged || invalidReplacement('prometheus_token') || (!!localSettings.prometheus_enabled && !prometheusHasToken) || saveManualConnection.isPending}>
                {t('settings.credentials.saveConnection')}
              </Button>
            </CardContent>
          </Card>

          {/* Cloud Link — pairing this farm with a BamDude portal. Panel owns
              its own status/audit queries and renders nothing without
              `cloud_link:manage`. */}
          <CloudLinkSettings />
        </div>
      </div>
      )}
      {/* ══════ /NETWORK TAB ══════ */}

      {/* Home Assistant Test Connection Modal */}
      {haTestResult && (
        <Modal
          onClose={() => setHaTestResult(null)}
          hideClose
          ariaLabel={haTestResult.success ? t('settings.connectionSuccessful') : t('settings.connectionFailed')}
          size="md"
        >
          <div className="p-4">
            <div className="flex items-center gap-3 mb-4">
              {haTestResult.success ? (
                <CheckCircle className="w-8 h-8 text-green-600 dark:text-green-400" />
              ) : (
                <XCircle className="w-8 h-8 text-red-600 dark:text-red-400" />
              )}
              <h3 className="text-lg font-medium text-white">
                {haTestResult.success ? t('settings.connectionSuccessful') : t('settings.connectionFailed')}
              </h3>
            </div>
            <p className="text-bambu-gray mb-4">
              {haTestResult.success
                ? haTestResult.message || t('settings.haConnectionSuccess')
                : haTestResult.reason
                  ? t(`settings.haTestReasons.${haTestResult.reason}`, { defaultValue: haTestResult.error || t('settings.haConnectionFailed') })
                  : haTestResult.error || t('settings.haConnectionFailed')}
            </p>
            <div className="flex justify-end">
              <Button
                variant="primary"
                onClick={() => setHaTestResult(null)}
              >
                {t('settings.ok')}
              </Button>
            </div>
          </div>
        </Modal>
      )}

      {/* ══════ SMART PLUGS TAB ══════ */}
      {activeTab === 'plugs' && (
        <div>
          <div className="flex items-start justify-between mb-4">
            <div>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Plug className="w-5 h-5 text-bambu-green" />
                {t('settings.smartPlugs')}
              </h2>
              <p className="text-sm text-bambu-gray">
                {t('settings.smartPlugsDescription')}
              </p>
            </div>
            <div className="flex items-center gap-2 pt-1 shrink-0">
              {smartPlugs && smartPlugs.filter(p => p.enabled).length > 1 && (
                <>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="whitespace-nowrap"
                    onClick={() => setShowBulkPlugConfirm('on')}
                    disabled={bulkPlugActionMutation.isPending}
                    title={t('settings.turnAllPlugsOn')}
                  >
                    {bulkPlugActionMutation.isPending ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <Power className="w-4 h-4 text-bambu-green" />
                    )}
                    {t('settings.allOn')}
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="whitespace-nowrap"
                    onClick={() => setShowBulkPlugConfirm('off')}
                    disabled={bulkPlugActionMutation.isPending}
                    title={t('settings.turnAllPlugsOff')}
                  >
                    {bulkPlugActionMutation.isPending ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <PowerOff className="w-4 h-4 text-red-600 dark:text-red-400" />
                    )}
                    {t('settings.allOff')}
                  </Button>
                </>
              )}
              <Button
                className="whitespace-nowrap"
                onClick={() => {
                  setEditingPlug(null);
                  setShowPlugModal(true);
                }}
              >
                <Plus className="w-4 h-4" />
                {t('settings.addSmartPlug')}
              </Button>
            </div>
          </div>

          {/* The coordinator lives here rather than in its own tab: it exists to
              serve plugs, so this is where an operator looks for it, and the tab
              strip is already eleven entries long. */}
          <ZigbeeCoordinatorCard onAdoptSensor={setAdoptSensorDevice} />

          {/* A stalled energy counter warns once per episode, then again this often while it stays stalled. */}
          <Card className="mb-4">
            <CardContent>
              <div className="flex items-center justify-between gap-4">
                <div>
                  <label htmlFor="plug-stall-reminder-hours" className="block text-sm text-white">
                    {t('settings.plugStallReminderHours')}
                  </label>
                  <p className="text-xs text-bambu-gray mt-1">{t('settings.plugStallReminderHoursHelp')}</p>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <NumberInput
                    id="plug-stall-reminder-hours"
                    min={0}
                    max={720}
                    step={1}
                    value={localSettings.plug_stall_reminder_hours ?? 24}
                    onChange={(v) => updateSetting('plug_stall_reminder_hours', Math.round(v))}
                    fallback={24}
                    className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center"
                  />
                  <span className="text-bambu-gray">{t('settings.plugStallReminderHoursUnit')}</span>
                </div>
              </div>
            </CardContent>
          </Card>

          {/* Energy Summary Card */}
          {smartPlugs && smartPlugs.length > 0 && (
            <Card className="mb-4">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <Zap className="w-4 h-4 text-yellow-600 dark:text-yellow-400" />
                  {t('settings.energySummary')}
                  {energyLoading && (
                    <Loader2 className="w-4 h-4 animate-spin text-bambu-gray ml-2" />
                  )}
                </h3>
              </CardHeader>
              <CardContent>
                {plugEnergySummary ? (
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                    {/* Current Power */}
                    <div className="bg-bambu-dark rounded-lg p-3">
                      <div className="flex items-center gap-2 text-bambu-gray text-xs mb-1">
                        <Zap className="w-3 h-3" />
                        {t('settings.currentPower')}
                      </div>
                      <div className="text-xl font-bold text-white">
                        {plugEnergySummary.totalPower.toFixed(1)}
                        <span className="text-sm font-normal text-bambu-gray ml-1">W</span>
                      </div>
                      <div className="text-xs text-bambu-gray mt-1">
                        {t('settings.plugsOnline', { reachable: plugEnergySummary.reachableCount, total: plugEnergySummary.totalPlugs })}
                      </div>
                    </div>

                    {/* Today */}
                    <div className="bg-bambu-dark rounded-lg p-3">
                      <div className="flex items-center gap-2 text-bambu-gray text-xs mb-1">
                        <Calendar className="w-3 h-3" />
                        {t('settings.today')}
                      </div>
                      <div className="text-xl font-bold text-white">
                        {plugEnergySummary.totalToday.toFixed(3)}
                        <span className="text-sm font-normal text-bambu-gray ml-1">kWh</span>
                      </div>
                      {(localSettings?.energy_cost_per_kwh ?? 0) > 0 && (
                        <div className="text-xs text-bambu-gray mt-1">
                          ~{(plugEnergySummary.totalToday * (localSettings?.energy_cost_per_kwh ?? 0)).toFixed(2)} {getCurrencySymbol(localSettings?.currency || 'USD')}
                        </div>
                      )}
                    </div>

                    {/* Yesterday */}
                    <div className="bg-bambu-dark rounded-lg p-3">
                      <div className="flex items-center gap-2 text-bambu-gray text-xs mb-1">
                        <TrendingUp className="w-3 h-3" />
                        {t('settings.yesterday')}
                      </div>
                      <div className="text-xl font-bold text-white">
                        {plugEnergySummary.totalYesterday.toFixed(3)}
                        <span className="text-sm font-normal text-bambu-gray ml-1">kWh</span>
                      </div>
                      {(localSettings?.energy_cost_per_kwh ?? 0) > 0 && (
                        <div className="text-xs text-bambu-gray mt-1">
                          ~{(plugEnergySummary.totalYesterday * (localSettings?.energy_cost_per_kwh ?? 0)).toFixed(2)} {getCurrencySymbol(localSettings?.currency || 'USD')}
                        </div>
                      )}
                    </div>

                    {/* Total Lifetime */}
                    <div className="bg-bambu-dark rounded-lg p-3">
                      <div className="flex items-center gap-2 text-bambu-gray text-xs mb-1">
                        <DollarSign className="w-3 h-3" />
                        {t('settings.total')}
                      </div>
                      <div className="text-xl font-bold text-white">
                        {plugEnergySummary.totalLifetime.toFixed(3)}
                        <span className="text-sm font-normal text-bambu-gray ml-1">kWh</span>
                      </div>
                      {/* No money here: a lifetime total spans every price there ever was, and
                          today's price times all of it is nobody's bill. The Statistics page costs
                          the plugs' energy at the price of its own time. */}
                    </div>
                  </div>
                ) : !energyLoading ? (
                  <p className="text-sm text-bambu-gray">
                    {t('settings.enablePlugsForSummary')}
                  </p>
                ) : null}
              </CardContent>
            </Card>
          )}

          {plugsLoading ? (
            <LoadingBlock label={t('common.loading')} className="py-12 text-bambu-gray" />
          ) : smartPlugs && smartPlugs.length > 0 ? (
              <Card className="mb-4">
                <CardContent className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                    {smartPlugs.map((plug) => (
                      <SmartPlugCard
                        key={plug.id}
                        plug={plug}
                        onEdit={(p) => {
                          setEditingPlug(p);
                          setShowPlugModal(true);
                        }}
                      />
                    ))}
                </CardContent>
              </Card>
          ) : (
            <Card>
              <CardContent className="py-12">
                <div className="text-center text-bambu-gray">
                  <Plug className="w-16 h-16 mx-auto mb-4 opacity-30" />
                  <p className="text-lg font-medium text-white mb-2">{t('settings.noSmartPlugsTitle')}</p>
                  <p className="text-sm mb-4">{t('settings.noSmartPlugsDescription')}</p>
                  <Button
                    onClick={() => {
                      setEditingPlug(null);
                      setShowPlugModal(true);
                    }}
                  >
                    <Plus className="w-4 h-4" />
                    {t('settings.addFirstSmartPlug')}
                  </Button>
                </div>
              </CardContent>
            </Card>
          )}

          <SensorsSection adoptDevice={adoptSensorDevice} onAdoptHandled={() => setAdoptSensorDevice(null)} />
        </div>
      )}
      {/* ══════ /SMART PLUGS TAB ══════ */}

      {/* ══════ NOTIFICATIONS TAB ══════ */}
      {activeTab === 'notifications' && (<>
        {/* Sub-tabs */}
        <div className="flex gap-1 mb-4 border-b border-bambu-dark-tertiary">
          <button
            onClick={() => setNotifSubTab('providers')}
            className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${notifSubTab === 'providers' ? 'text-bambu-green border-bambu-green' : 'text-bambu-gray border-transparent hover:text-white'}`}
          >
            <Bell className="w-4 h-4 inline mr-1.5 -mt-0.5" />
            {t('settings.providers')}
          </button>
          <button
            onClick={() => setNotifSubTab('templates')}
            className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${notifSubTab === 'templates' ? 'text-bambu-green border-bambu-green' : 'text-bambu-gray border-transparent hover:text-white'}`}
          >
            <FileText className="w-4 h-4 inline mr-1.5 -mt-0.5" />
            {t('settings.messageTemplates')}
          </button>
        </div>

        {/* Providers Sub-tab */}
        {notifSubTab === 'providers' && (
          <div>
            {/* Settings + Actions bar */}
            <div className="flex items-center justify-end mb-4">
              <div className="flex items-center gap-2">
                <Button size="sm" variant="secondary" onClick={() => setShowLogViewer(true)}>
                  <History className="w-4 h-4" />
                  {t('settings.log')}
                </Button>
                {notificationProviders && notificationProviders.length > 0 && (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => { setTestAllResult(null); testAllMutation.mutate(); }}
                    disabled={testAllMutation.isPending}
                  >
                    {testAllMutation.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />}
                    {t('settings.testAll')}
                  </Button>
                )}
                <Button size="sm" onClick={() => { setEditingProvider(null); setShowNotificationModal(true); }}>
                  <Plus className="w-4 h-4" />
                  {t('settings.addNotificationProvider')}
                </Button>
              </div>
            </div>

            {/* User Notifications Toggle */}
            {advancedAuthStatus?.advanced_auth_enabled && (
              <Card className="mb-4">
                <CardContent className="py-3">
                  <div className="flex items-center justify-between">
                    <div>
                      <p className="text-white text-sm font-medium">{t('settings.userNotificationsEnabled')}</p>
                      <p className="text-xs text-bambu-gray">{t('settings.userNotificationsEnabledDescription')}</p>
                    </div>
                    <Toggle
                      checked={localSettings.user_notifications_enabled ?? true}
                      onChange={(checked) => updateSetting('user_notifications_enabled', checked)}
                    />
                  </div>
                </CardContent>
              </Card>
            )}

            {/* Test All Results */}
            {testAllResult && (
              <Card className="mb-4">
                <CardContent className="py-3">
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-sm font-medium text-white">{t('settings.testResults')}</span>
                    <button onClick={() => setTestAllResult(null)} className="text-bambu-gray hover:text-white text-xs">
                      {t('common.dismiss')}
                    </button>
                  </div>
                  <div className="flex items-center gap-4 text-sm mb-2">
                    <span className="flex items-center gap-1 text-bambu-green">
                      <CheckCircle className="w-4 h-4" />
                      {t('settings.testPassedCount', { count: testAllResult.success })}
                    </span>
                    {testAllResult.failed > 0 && (
                      <span className="flex items-center gap-1 text-red-700 dark:text-red-400">
                        <XCircle className="w-4 h-4" />
                        {t('settings.testFailedCount', { count: testAllResult.failed })}
                      </span>
                    )}
                  </div>
                  {testAllResult.results.filter(r => !r.success).length > 0 && (
                    <div className="space-y-1 mt-2 pt-2 border-t border-bambu-dark-tertiary">
                      {testAllResult.results.filter(r => !r.success).map((result) => (
                        <div key={result.provider_id} className="text-xs text-red-700 dark:text-red-400">
                          <span className="font-medium">{result.provider_name}:</span> {result.message}
                        </div>
                      ))}
                    </div>
                  )}
                </CardContent>
              </Card>
            )}

            {/* Provider list - full width, vertical stack */}
            {providersLoading ? (
              <LoadingBlock label={t('common.loading')} className="py-12 text-bambu-gray" />
            ) : notificationProviders && notificationProviders.length > 0 ? (
              <div className="space-y-3">
                {notificationProviders.map((provider) => (
                  <NotificationProviderCard
                    key={provider.id}
                    provider={provider}
                    onEdit={(p) => { setEditingProvider(p); setShowNotificationModal(true); }}
                  />
                ))}
              </div>
            ) : (
              <Card>
                <CardContent className="py-8">
                  <div className="text-center text-bambu-gray">
                    <Bell className="w-12 h-12 mx-auto mb-3 opacity-30" />
                    <p className="text-sm font-medium text-white mb-2">{t('settings.noProvidersTitle')}</p>
                    <p className="text-xs mb-3">{t('settings.noProvidersDescription')}</p>
                    <Button size="sm" onClick={() => { setEditingProvider(null); setShowNotificationModal(true); }}>
                      <Plus className="w-4 h-4" />
                      {t('settings.addProvider')}
                    </Button>
                  </div>
                </CardContent>
              </Card>
            )}
          </div>
        )}

        {/* Templates Sub-tab */}
        {notifSubTab === 'templates' && (
          <div>
            <p className="text-sm text-bambu-gray mb-4">
              {t('settings.messageTemplatesDescription')}
            </p>

            {templatesLoading ? (
              <LoadingBlock label={t('common.loading')} className="py-8 text-bambu-gray" />
            ) : notificationTemplates && notificationTemplates.length > 0 ? (
              (() => {
                // Per-event metadata: which group it belongs to and which
                // channels actually consume the template at dispatch time.
                // Source of truth is static — the channel/group info doesn't
                // change at runtime, it's purely for the operator's mental
                // model. Anything not listed lands in 'other'.
                type EventGroup =
                  | 'print'
                  | 'printer'
                  | 'ams'
                  | 'queue'
                  | 'userEmail'
                  | 'system'
                  | 'test'
                  | 'other';
                type EventChannel = 'all' | 'email' | 'test';

                const EVENT_META: Record<string, { group: EventGroup; channel: EventChannel }> = {
                  // Print lifecycle — fan out to every provider that wants the event.
                  print_start: { group: 'print', channel: 'all' },
                  print_complete: { group: 'print', channel: 'all' },
                  print_failed: { group: 'print', channel: 'all' },
                  print_stopped: { group: 'print', channel: 'all' },
                  print_paused: { group: 'print', channel: 'all' },
                  print_resumed: { group: 'print', channel: 'all' },
                  print_progress: { group: 'print', channel: 'all' },
                  print_missing_spool_assignment: { group: 'print', channel: 'all' },
                  plate_not_empty: { group: 'print', channel: 'all' },
                  bed_cooled: { group: 'print', channel: 'all' },
                  first_layer_complete: { group: 'print', channel: 'all' },
                  pause_coming_up: { group: 'print', channel: 'all' },
                  print_outcome_unchecked: { group: 'print', channel: 'all' },
                  // Printer status
                  printer_offline: { group: 'printer', channel: 'all' },
                  printer_error: { group: 'printer', channel: 'all' },
                  filament_low: { group: 'printer', channel: 'all' },
                  maintenance_due: { group: 'printer', channel: 'all' },
                  // AMS — ams_ht_* reuse these templates (see notification_service.py)
                  ams_humidity_high: { group: 'ams', channel: 'all' },
                  ams_temperature_high: { group: 'ams', channel: 'all' },
                  // Queue
                  queue_job_added: { group: 'queue', channel: 'all' },
                  queue_job_started: { group: 'queue', channel: 'all' },
                  queue_job_waiting: { group: 'queue', channel: 'all' },
                  queue_job_skipped: { group: 'queue', channel: 'all' },
                  queue_job_failed: { group: 'queue', channel: 'all' },
                  queue_completed: { group: 'queue', channel: 'all' },
                  printer_queue_completed: { group: 'queue', channel: 'all' },
                  // Per-user "owner emails" — sent only via SMTP to job owner.
                  user_print_start: { group: 'userEmail', channel: 'email' },
                  user_print_complete: { group: 'userEmail', channel: 'email' },
                  user_print_failed: { group: 'userEmail', channel: 'email' },
                  user_print_stopped: { group: 'userEmail', channel: 'email' },
                  // System emails — welcome, password reset.
                  user_created: { group: 'system', channel: 'email' },
                  password_reset: { group: 'system', channel: 'email' },
                  // Test helper used by the "Send test" buttons.
                  test: { group: 'test', channel: 'test' },
                };

                const GROUP_ORDER: EventGroup[] = ['print', 'printer', 'ams', 'queue', 'userEmail', 'system', 'test', 'other'];

                // Bucket templates by group, alphabetised within each bucket.
                const buckets: Record<EventGroup, typeof notificationTemplates> = {
                  print: [],
                  printer: [],
                  ams: [],
                  queue: [],
                  userEmail: [],
                  system: [],
                  test: [],
                  other: [],
                };
                for (const tmpl of notificationTemplates) {
                  const group = EVENT_META[tmpl.event_type]?.group ?? 'other';
                  buckets[group].push(tmpl);
                }
                for (const g of GROUP_ORDER) {
                  buckets[g].sort((a, b) => a.name.localeCompare(b.name));
                }

                const channelBadge = (channel: EventChannel) => {
                  if (channel === 'email') {
                    return (
                      <span className="px-1.5 py-0.5 bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300 text-[10px] rounded uppercase tracking-wide">
                        {t('settings.notificationChannels.email')}
                      </span>
                    );
                  }
                  if (channel === 'test') {
                    return (
                      <span className="px-1.5 py-0.5 bg-amber-500/20 text-amber-700 dark:text-amber-300 text-[10px] rounded uppercase tracking-wide">
                        {t('settings.notificationChannels.test')}
                      </span>
                    );
                  }
                  return (
                    <span className="px-1.5 py-0.5 bg-bambu-green/20 text-bambu-green text-[10px] rounded uppercase tracking-wide">
                      {t('settings.notificationChannels.all')}
                    </span>
                  );
                };

                return (
                  <div className="space-y-4">
                    {GROUP_ORDER.map((group) => {
                      const items = buckets[group];
                      if (items.length === 0) return null;
                      return (
                        <div key={group}>
                          <h4 className="text-xs text-bambu-gray uppercase tracking-wide mb-2">
                            {t(`settings.notificationTemplateGroups.${group}`)}
                          </h4>
                          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2">
                            {items.map((template) => {
                              const meta = EVENT_META[template.event_type] ?? { channel: 'all' as EventChannel };
                              return (
                                <Card
                                  key={template.id}
                                  className="cursor-pointer hover:border-bambu-green/50 transition-colors"
                                  onClick={() => setEditingTemplate(template)}
                                >
                                  <CardContent className="py-2.5 px-3">
                                    <div className="flex items-center justify-between gap-2">
                                      <div className="min-w-0 flex-1">
                                        <div className="flex items-center gap-1.5">
                                          <p className="text-white font-medium text-sm truncate">{template.name}</p>
                                          {channelBadge(meta.channel)}
                                        </div>
                                        <p className="text-bambu-gray text-xs truncate mt-0.5">{template.title_template}</p>
                                      </div>
                                      <button
                                        className="p-1.5 hover:bg-bambu-dark-tertiary rounded transition-colors shrink-0"
                                        onClick={(e) => { e.stopPropagation(); setEditingTemplate(template); }}
                                      >
                                        <Edit2 className="w-4 h-4 text-bambu-gray" />
                                      </button>
                                    </div>
                                  </CardContent>
                                </Card>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                );
              })()
            ) : (
              <Card>
                <CardContent className="py-8">
                  <div className="text-center text-bambu-gray">
                    <FileText className="w-12 h-12 mx-auto mb-3 opacity-30" />
                    <p className="text-sm">{t('settings.noTemplatesAvailable')}</p>
                  </div>
                </CardContent>
              </Card>
            )}
          </div>
        )}
      </>)}
      {/* ══════ /NOTIFICATIONS TAB ══════ */}

      {/* ══════ CAMERA TAB ══════ */}
      {/* Everything about cameras in one place: how a camera opens, the light,
          the cameras themselves, and the tokens and overlay addresses that let
          something outside the app watch one. */}
      {activeTab === 'camera' && localSettings && (
      <div className="flex flex-col lg:flex-row gap-4">
        <div className="space-y-4 lg:w-1/2">
          {/* Camera Settings */}
          <Card id="card-camera">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Video className="w-5 h-5 text-bambu-green" />
                {t('settings.camera')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  {t('settings.cameraViewMode')}
                </label>
                <Select
                  className="w-full"
                  value={localSettings.camera_view_mode ?? 'window'}
                  onChange={(e) => updateSetting('camera_view_mode', e.target.value as 'window' | 'embedded')}
                >
                  <option value="window">{t('settings.newWindow')}</option>
                  <option value="embedded">{t('settings.embeddedOverlay')}</option>
                </Select>
                <p className="text-xs text-bambu-gray mt-1">
                  {localSettings.camera_view_mode === 'embedded'
                    ? t('settings.cameraOverlayDescription')
                    : t('settings.cameraWindowDescription')}
                </p>
                <p className="text-xs text-bambu-gray mt-1">{t('settings.cameraViewModeDefaultHint')}</p>
              </div>

              {/* The chamber light for the camera (backend services/camera_light).
                  Off by default; only a light that is off is switched on, and only
                  a light BamDude switched on is switched off. Obico is a separate
                  yes because it polls the camera for the whole print. */}
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.cameraLightAuto')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.cameraLightAutoDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.camera_light_auto ?? false}
                    onChange={(e) => updateSetting('camera_light_auto', e.target.checked)}
                    className="sr-only peer"
                  />
                <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              {localSettings.camera_light_auto && (localSettings.obico_enabled || localSettings.octoeverywhere_enabled) && (
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('settings.cameraLightAutoObico')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.cameraLightAutoObicoDescription')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localSettings.camera_light_auto_obico ?? false}
                    onChange={(e) => updateSetting('camera_light_auto_obico', e.target.checked)}
                    className="sr-only peer"
                  />
                <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
              )}

              {/* External Cameras Section */}
              <div className="border-t border-bambu-dark-tertiary pt-4 mt-4">
                <h3 className="text-sm font-medium text-white mb-2">{t('settings.externalCameras')}</h3>
                <p className="text-xs text-bambu-gray mb-3">
                  {t('settings.externalCamerasDescription')}
                </p>

                {printers && printers.length > 0 ? (
                  <div className="space-y-3">
                    {printers.map(printer => (
                      <div key={printer.id} className="p-3 bg-bambu-dark rounded-lg">
                        <div className="flex items-center justify-between mb-2">
                          <span className="text-white font-medium text-sm">{printer.name}</span>
                          <label className="relative inline-flex items-center cursor-pointer">
                            <input
                              type="checkbox"
                              checked={printer.external_camera_enabled}
                              onChange={(e) => handleUpdatePrinterCamera(printer.id, { enabled: e.target.checked })}
                              className="sr-only peer"
                            />
                            <div className="w-9 h-5 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-bambu-green"></div>
                          </label>
                        </div>

                        {printer.external_camera_enabled && (
                          <div className="space-y-2 mt-2">
                            {printer.external_camera_type === 'usb' && hasPermission('printers:update') ? (
                              <UsbCameraDevicePicker
                                printerName={printer.name}
                                printerId={printer.id}
                                value={localCameraUrls[printer.id] ?? ''}
                                stored={!!printer.external_camera_url_configured}
                                listing={usbCameras.data}
                                isFetching={usbCameras.isFetching}
                                isError={usbCameras.isError}
                                onRefresh={() => void usbCameras.refetch()}
                                onSelect={(path) => handleCameraUrlChange(printer.id, path)}
                              />
                            ) : (
                              <input
                                type="password"
                                autoComplete="new-password"
                                aria-label={t('settings.cameraPlaceholderUrl')}
                                placeholder={printer.external_camera_url_configured ? t('settings.cameraCredentialStored') : t('settings.cameraPlaceholderUrl')}
                                value={localCameraUrls[printer.id] ?? ''}
                                onChange={(e) => handleCameraUrlChange(printer.id, e.target.value)}
                                className="w-full px-3 py-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded text-white text-sm focus:border-bambu-green focus:outline-none"
                              />
                            )}
                            {printer.external_camera_url_configured && (
                              <div className="flex items-center justify-between gap-2 text-xs text-bambu-gray">
                                <span>{printer.external_camera_host || t('settings.cameraCredentialStored')}</span>
                                <Button size="sm" variant="secondary" onClick={() => {
                                  clearTimeout(cameraUrlSaveTimeoutRef.current[printer.id]);
                                  setLocalCameraUrls(prev => ({ ...prev, [printer.id]: '' }));
                                  updatePrinterMutation.mutate({ id: printer.id, data: { external_camera_enabled: false, secret_actions: { external_camera_url: 'clear' } } });
                                }}>{t('settings.clearCameraUrl')}</Button>
                              </div>
                            )}
                            <div className="flex gap-2">
                              <Select
                                tone="raised"
                                className="flex-1"
                                value={printer.external_camera_type || 'mjpeg'}
                                onChange={(e) => handleUpdatePrinterCamera(printer.id, { type: e.target.value })}
                              >
                                <option value="mjpeg">{t('settings.cameraTypeMjpeg')}</option>
                                <option value="rtsp">{t('settings.cameraTypeRtsp')}</option>
                                <option value="snapshot">{t('settings.cameraTypeSnapshot')}</option>
                                <option value="usb">{t('settings.cameraTypeUsb')}</option>
                              </Select>
                              <Button
                                size="sm"
                                variant="secondary"
                                onClick={() => handleTestExternalCamera(printer.id, localCameraUrls[printer.id] ?? '', printer.external_camera_type || 'mjpeg')}
                                disabled={extCameraTestLoading[printer.id] || !(localCameraUrls[printer.id] || printer.external_camera_url_configured)}
                              >
                                {extCameraTestLoading[printer.id] ? (
                                  <Loader2 className="w-4 h-4 animate-spin" />
                                ) : (
                                  t('settings.test')
                                )}
                              </Button>
                            </div>
                            {extCameraTestResults[printer.id] && (
                              <div className={`text-xs flex items-center gap-1 ${extCameraTestResults[printer.id]?.success ? 'text-green-500' : 'text-red-500'}`}>
                                {extCameraTestResults[printer.id]?.success ? (
                                  <>
                                    <CheckCircle className="w-3 h-3" />
                                    {t('settings.connected')}{extCameraTestResults[printer.id]?.resolution && ` (${extCameraTestResults[printer.id]?.resolution})`}
                                  </>
                                ) : (
                                  <>
                                    <XCircle className="w-3 h-3" />
                                    {extCameraTestResults[printer.id]?.error || t('settings.toast.connectionFailed')}
                                  </>
                                )}
                              </div>
                            )}
                            {(printer.external_camera_type === 'mjpeg' || printer.external_camera_type === 'rtsp' || printer.external_camera_type === 'usb') && (
                              <div className="space-y-1">
                                <label className="text-xs text-bambu-gray">{t('settings.cameraSnapshotUrl', 'Snapshot URL (optional)')}</label>
                                <div className="flex gap-2">
                                  <input
                                    type="password"
                                    autoComplete="new-password"
                                    placeholder={t('settings.cameraSnapshotUrlPlaceholder', 'http://192.168.1.61:1984/api/frame.jpeg?src=printer')}
                                    value={localSnapshotUrls[printer.id] ?? ''}
                                    onChange={(e) => handleSnapshotUrlChange(printer.id, e.target.value)}
                                    className="flex-1 px-3 py-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded text-white text-sm focus:border-bambu-green focus:outline-none"
                                  />
                                  <Button
                                    size="sm"
                                    variant="secondary"
                                    onClick={() => handleTestExternalCamera(printer.id, localSnapshotUrls[printer.id] ?? '', 'snapshot', 'snapshot')}
                                    disabled={extCameraTestLoading[printer.id] || !(localSnapshotUrls[printer.id] || printer.external_camera_snapshot_url_configured)}
                                  >
                                    {extCameraTestLoading[printer.id] ? (
                                      <Loader2 className="w-4 h-4 animate-spin" />
                                    ) : (
                                      t('settings.test')
                                    )}
                                  </Button>
                                </div>
                                {printer.external_camera_snapshot_url_configured && (
                                  <Button size="sm" variant="secondary" onClick={() => {
                                    clearTimeout(snapshotUrlSaveTimeoutRef.current[printer.id]);
                                    setLocalSnapshotUrls(prev => ({ ...prev, [printer.id]: '' }));
                                    updatePrinterMutation.mutate({ id: printer.id, data: { secret_actions: { external_camera_snapshot_url: 'clear' } } });
                                  }}>{t('settings.clearCameraUrl')}</Button>
                                )}
                                <p className="text-xs text-bambu-gray opacity-75">
                                  {t('settings.cameraSnapshotUrlHelp', 'Single-frame URL used for notification thumbnails, finish photos, timelapse and plate detection. Leave blank to capture from the live stream above. Useful for go2rtc (/api/frame.jpeg) and IP cameras with a dedicated snapshot endpoint.')}
                                </p>
                              </div>
                            )}
                            <div className="flex items-center gap-2">
                              <label className="text-xs text-bambu-gray">{t('settings.cameraRotation')}</label>
                              <Select
                                size="xs"
                                tone="raised"
                                value={printer.camera_rotation || 0}
                                onChange={(e) => handleUpdatePrinterCamera(printer.id, { rotation: parseInt(e.target.value) })}
                              >
                                <option value={0}>0°</option>
                                <option value={90}>90°</option>
                                <option value={180}>180°</option>
                                <option value={270}>270°</option>
                              </Select>
                            </div>
                          </div>
                        )}
                        {/* The printer's own answer on the light for the camera. Hidden
                            only for a printer that is connected and has reported no
                            chamber light: an offline one keeps its selector, so it can be
                            set before the printer is up. */}
                        {cameraLightSelectable(printer.id) && (
                          <div className="flex items-center gap-2 mt-2">
                            <label className="text-xs text-bambu-gray" htmlFor={`camera-light-${printer.id}`}>{t('settings.printerCameraLight')}</label>
                            <Select
                              size="xs"
                              tone="raised"
                              id={`camera-light-${printer.id}`}
                              value={printer.camera_light_auto ?? 'inherit'}
                              onChange={(e) => handleUpdatePrinterCamera(printer.id, { light: e.target.value as CameraLightPolicy })}
                            >
                              <option value="inherit">{t('settings.printerCameraLightInherit')}</option>
                              <option value="off">{t('settings.printerCameraLightOff')}</option>
                            </Select>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-xs text-bambu-gray italic">{t('settings.noPrintersConfigured')}</p>
                )}
              </div>

              {/* Cameras that belong to no printer — a room, a shelf, a dryer.
                  Same card as the printers' external cameras, because everything
                  about cameras is configured here; a different object, because a
                  camera of a place feeds none of a printer's consumers. */}
              <StandaloneCamerasPanel />
            </CardContent>
          </Card>
        </div>
        <div className="space-y-4 lg:w-1/2">
          {/* Long-lived camera, Cam Wall, overlay and monitor tokens (#1108) */}
          <Card>
            <CardHeader>
              <h3
                className="text-base font-semibold text-white flex items-center gap-2"
                id="card-camera-tokens"
              >
                <Video className="w-4 h-4 text-bambu-green" />
                {t('cameraTokens.title')}
              </h3>
            </CardHeader>
            <CardContent>
              <CameraTokensPanel refreshKey={overlayTokensCreated} />
            </CardContent>
          </Card>

          {/* Streaming-overlay URL builder. Sits under the camera tokens it
              usually needs — an overlay on a login-enabled deployment is a
              token plus a URL, and both are made here. */}
          <Card>
            <CardHeader>
              <h3 className="text-base font-semibold text-white flex items-center gap-2" id="card-stream-overlay">
                <MonitorPlay className="w-4 h-4 text-bambu-green" />
                {t('streamOverlay.builder.title')}
              </h3>
            </CardHeader>
            <CardContent>
              <StreamOverlayBuilder onTokenCreated={() => setOverlayTokensCreated((count) => count + 1)} />
            </CardContent>
          </Card>
        </div>
      </div>
      )}
      {/* ══════ /CAMERA TAB ══════ */}

      {/* ══════ API KEYS TAB ══════ */}
      {activeTab === 'apikeys' && (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          {/* Left Column - API Keys Management */}
          <div>
            <CredentialRolloutNotice />
            <div className="flex items-start justify-between gap-4 mb-4">
              <div className="flex-1">
                <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                  <Key className="w-5 h-5 text-bambu-green" />
                  {t('settings.apiKeys')}
                </h2>
                <p className="text-sm text-bambu-gray">
                  {t('settings.apiKeysDescription')}
                </p>
              </div>
              <Button size="sm" onClick={() => setShowCreateAPIKey(true)} className="flex-shrink-0">
                <Plus className="w-4 h-4" />
                {t('settings.createKey')}
              </Button>
            </div>

            {/* Created Key Display */}
            {createdAPIKey && (
              <Card className="mb-4 border-bambu-green">
                <CardContent className="py-4">
                  <div className="flex items-start gap-3">
                    <CheckCircle className="w-5 h-5 text-bambu-green flex-shrink-0 mt-0.5" />
                    <div className="flex-1">
                      <p className="text-white font-medium mb-1">{t('settings.apiKeyCreated')}</p>
                      <p className="text-sm text-bambu-gray mb-2">
                        {t('settings.apiKeyCopyWarning')}
                      </p>
                      <div className="flex items-center gap-2 bg-bambu-dark rounded-lg p-2">
                        <code className="flex-1 text-sm text-bambu-green font-mono break-all">
                          {createdAPIKey}
                        </code>
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={async () => {
                            try {
                              if (navigator.clipboard && navigator.clipboard.writeText) {
                                await navigator.clipboard.writeText(createdAPIKey);
                              } else {
                                const textArea = document.createElement('textarea');
                                textArea.value = createdAPIKey;
                                textArea.style.position = 'fixed';
                                textArea.style.left = '-999999px';
                                document.body.appendChild(textArea);
                                textArea.select();
                                document.execCommand('copy');
                                document.body.removeChild(textArea);
                              }
                              showToast(t('settings.toast.keyCopied'));
                            } catch {
                              showToast(t('settings.toast.copyFailed'), 'error');
                            }
                          }}
                        >
                          <Copy className="w-4 h-4" />
                        </Button>
                      </div>
                      <div className="flex gap-2 mt-3">
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() => {
                            setTestApiKey(createdAPIKey);
                            showToast(t('settings.toast.keyAddedToBrowser'));
                          }}
                        >
                          {t('settings.useInApiBrowser')}
                        </Button>
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() => setCreatedAPIKey(null)}
                        >
                          {t('common.dismiss')}
                        </Button>
                      </div>
                    </div>
                  </div>
                </CardContent>
              </Card>
            )}

            {/* Create Key Form */}
            {showCreateAPIKey && (
              <Card className="mb-4">
                <CardHeader>
                  <h3 className="text-base font-semibold text-white">{t('settings.createNewApiKey')}</h3>
                </CardHeader>
                <CardContent className="space-y-4">
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">{t('settings.keyName')}</label>
                    <input
                      type="text"
                      value={newAPIKeyName}
                      onChange={(e) => setNewAPIKeyName(e.target.value)}
                      placeholder={t('settings.keyNamePlaceholder')}
                      className="accent-bambu-green w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="block text-sm text-bambu-gray mb-2">{t('common.permissions')}</label>
                    <Button variant="secondary" size="sm" className="mb-3" onClick={() => setNewAPIKeyPermissions({ ...mcpKeyPreset })}>
                      {t('settings.mcpKeyPreset')}
                    </Button>
                    <div className="space-y-2">
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input type="checkbox" className="accent-bambu-green w-4 h-4" checked={newAPIKeyPermissions.can_access_mcp}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_access_mcp: e.target.checked, can_read_mcp_logs: e.target.checked && prev.can_read_mcp_logs, can_read_mcp_personal: e.target.checked && prev.can_read_mcp_personal }))} />
                        <div><span className="text-white">{t('settings.mcpAccess')}</span><p className="text-xs text-bambu-gray">{t('settings.mcpAccessDescription')}</p></div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input type="checkbox" className="accent-bambu-green w-4 h-4" disabled={!newAPIKeyPermissions.can_access_mcp}
                          checked={newAPIKeyPermissions.can_read_mcp_logs}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_read_mcp_logs: e.target.checked }))} />
                        <div><span className="text-white">{t('settings.mcpLogs')}</span><p className="text-xs text-bambu-gray">{t('settings.mcpLogsDescription')}</p></div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input type="checkbox" className="accent-bambu-green w-4 h-4" disabled={!newAPIKeyPermissions.can_access_mcp}
                          checked={newAPIKeyPermissions.can_read_mcp_personal}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_read_mcp_personal: e.target.checked }))} />
                        <div><span className="text-white">{t('settings.mcpPersonal')}</span><p className="text-xs text-bambu-gray">{t('settings.mcpPersonalDescription')}</p></div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_read_status}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_read_status: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.readStatus')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.readStatusDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_queue}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_queue: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.manageQueue')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.manageQueueDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_control_printer}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_control_printer: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.controlPrinter')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.controlPrinterDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_access_cloud}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_access_cloud: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.allowCloudAccess')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.allowCloudAccessDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_manage_library}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_manage_library: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.manageLibrary')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.manageLibraryDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_manage_inventory}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_manage_inventory: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.manageInventory')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.manageInventoryDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_manage_maintenance}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_manage_maintenance: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.manageMaintenance')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.manageMaintenanceDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_manage_archives}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_manage_archives: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.manageArchives')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.manageArchivesDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_manage_projects}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_manage_projects: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.manageProjects')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.manageProjectsDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_print_labels}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_print_labels: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.printLabels')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.printLabelsDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_update_energy_cost}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_update_energy_cost: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.updateEnergyCost')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.updateEnergyCostDescription')}</p>
                        </div>
                      </label>
                      <label className="flex items-center gap-3 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={newAPIKeyPermissions.can_send_notifications}
                          onChange={(e) => setNewAPIKeyPermissions(prev => ({ ...prev, can_send_notifications: e.target.checked }))}
                          className="accent-bambu-green w-4 h-4 text-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark focus:ring-bambu-green"
                        />
                        <div>
                          <span className="text-white">{t('settings.sendNotifications')}</span>
                          <p className="text-xs text-bambu-gray">{t('settings.sendNotificationsDescription')}</p>
                        </div>
                      </label>
                    </div>
                  </div>
                  <div className="flex items-center gap-2 pt-2">
                    <Button
                      onClick={() => createAPIKeyMutation.mutate({
                        name: newAPIKeyName || t('settings.unnamedKey'),
                        ...newAPIKeyPermissions,
                      })}
                      disabled={createAPIKeyMutation.isPending}
                    >
                      {createAPIKeyMutation.isPending ? (
                        <Loader2 className="w-4 h-4 animate-spin" />
                      ) : (
                        <Plus className="w-4 h-4" />
                      )}
                      {t('settings.createKey')}
                    </Button>
                    <Button variant="secondary" onClick={() => setShowCreateAPIKey(false)}>
                      {t('common.cancel')}
                    </Button>
                  </div>
                </CardContent>
              </Card>
            )}

            {/* Existing Keys List */}
            {apiKeysLoading ? (
              <LoadingBlock label={t('common.loading')} className="py-12 text-bambu-gray" />
            ) : apiKeys && apiKeys.length > 0 ? (
              <div className="space-y-3">
                {apiKeys.map((key) => (
                  <Card key={key.id}>
                    <CardContent className="py-3">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-3">
                          <Key className={`w-5 h-5 ${key.enabled ? 'text-bambu-green' : 'text-bambu-gray'}`} />
                          <div>
                            <p className="text-white font-medium">{key.name}</p>
                            {(key.retired_reason || key.retired_at) && <RetiredCredentialNotice reason={key.retired_reason ?? ''} />}
                            <p className="text-xs text-bambu-gray">
                              {key.key_prefix}••••••••
                              {key.last_used && ` · ${t('settings.lastUsed')}: ${formatDateOnly(key.last_used, undefined, settings?.date_format as DateFormat | undefined)}`}
                            </p>
                          </div>
                        </div>
                        <div className="flex items-center gap-2">
                          {(key.retired_reason || key.retired_at) && user && hasPermission('api_keys:create') && <Button
                            variant="secondary" size="sm"
                            onClick={() => {
                              setNewAPIKeyName('');
                              setNewAPIKeyPermissions(previous => Object.fromEntries(
                                Object.keys(previous).map(name => [name, name === 'can_read_status'])
                              ) as typeof previous);
                              setShowCreateAPIKey(true);
                            }}
                          >{t('credentialRollout.createNewKey')}</Button>}
                          <div className="flex gap-1 text-xs">
                            {key.can_read_status && (
                              <span className="px-1.5 py-0.5 bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400 rounded">{t('settings.read')}</span>
                            )}
                            {key.can_queue && (
                              <span className="px-1.5 py-0.5 bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400 rounded">{t('queue.title')}</span>
                            )}
                            {key.can_control_printer && (
                              <span className="px-1.5 py-0.5 bg-orange-100 dark:bg-orange-500/20 text-orange-700 dark:text-orange-400 rounded">{t('settings.control')}</span>
                            )}
                            {key.can_access_cloud && (
                              <span className="px-1.5 py-0.5 bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-400 rounded">{t('settings.cloudBadge')}</span>
                            )}
                            {key.can_manage_library && (
                              <span className="px-1.5 py-0.5 bg-teal-100 dark:bg-teal-500/20 text-teal-700 dark:text-teal-400 rounded">{t('settings.libraryBadge')}</span>
                            )}
                            {key.can_manage_inventory && (
                              <span className="px-1.5 py-0.5 bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400 rounded">{t('settings.inventoryBadge')}</span>
                            )}
                            {key.can_manage_maintenance && (
                              <span className="px-1.5 py-0.5 bg-cyan-100 dark:bg-cyan-500/20 text-cyan-700 dark:text-cyan-400 rounded">{t('settings.maintenanceBadge')}</span>
                            )}
                            {key.can_manage_archives && (
                              <span className="px-1.5 py-0.5 bg-indigo-100 dark:bg-indigo-500/20 text-indigo-700 dark:text-indigo-400 rounded">{t('settings.archivesBadge')}</span>
                            )}
                            {key.can_manage_projects && (
                              <span className="px-1.5 py-0.5 bg-lime-100 dark:bg-lime-500/20 text-lime-700 dark:text-lime-400 rounded">{t('settings.projectsBadge')}</span>
                            )}
                            {key.can_print_labels && (
                              <span className="px-1.5 py-0.5 bg-pink-100 dark:bg-pink-500/20 text-pink-700 dark:text-pink-400 rounded">{t('settings.labelsBadge')}</span>
                            )}
                            {key.can_update_energy_cost && (
                              <span className="px-1.5 py-0.5 bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 rounded">{t('settings.energyCostBadge')}</span>
                            )}
                            {key.can_send_notifications && (
                              <span className="px-1.5 py-0.5 bg-sky-100 dark:bg-sky-500/20 text-sky-700 dark:text-sky-400 rounded">{t('settings.sendNotificationsBadge')}</span>
                            )}
                            {key.user_id === null && (
                              <span className="px-1.5 py-0.5 bg-bambu-dark-tertiary text-bambu-gray rounded">{t('settings.legacyBadge')}</span>
                            )}
                          </div>
                          <Button
                            variant="secondary"
                            size="sm"
                            onClick={() => setShowDeleteAPIKeyConfirm(key.id)}
                          >
                            <Trash2 className="w-4 h-4 text-red-600 dark:text-red-400" />
                          </Button>
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                ))}
              </div>
            ) : (
              <Card>
                <CardContent className="py-12">
                  <div className="text-center text-bambu-gray">
                    <Key className="w-16 h-16 mx-auto mb-4 opacity-30" />
                    <p className="text-lg font-medium text-white mb-2">{t('settings.apiKeysEmptyTitle')}</p>
                    <p className="text-sm mb-4">{t('settings.apiKeysEmptyDescription')}</p>
                    <Button onClick={() => setShowCreateAPIKey(true)}>
                      <Plus className="w-4 h-4" />
                      {t('settings.createFirstKey')}
                    </Button>
                  </div>
                </CardContent>
              </Card>
            )}

            {/* Webhook Documentation */}
            <Card className="mt-4">
              <CardHeader>
                <h3 className="text-base font-semibold text-white">{t('settings.webhookEndpoints')}</h3>
              </CardHeader>
              <CardContent className="space-y-3 text-sm">
                <p className="text-bambu-gray">
                  {t('settings.webhookApiKeyHint')}
                </p>
                <div className="space-y-2 font-mono text-xs">
                  <div className="p-2 bg-bambu-dark rounded">
                    <span className="text-blue-700 dark:text-blue-400">GET</span>{' '}
                    <span className="text-white">/api/v1/webhook/queue</span>
                    <span className="text-bambu-gray"> - {t('settings.webhook.queueStatus')}</span>
                  </div>
                  <div className="p-2 bg-bambu-dark rounded">
                    <span className="text-blue-700 dark:text-blue-400">GET</span>{' '}
                    <span className="text-white">/api/v1/webhook/printer/:id/status</span>
                    <span className="text-bambu-gray"> - {t('settings.webhook.printerStatus')}</span>
                  </div>
                  <div className="p-2 bg-bambu-dark rounded">
                    <span className="text-green-700 dark:text-green-400">POST</span>{' '}
                    <span className="text-white">/api/v1/webhook/printer/:id/start</span>
                    <span className="text-bambu-gray"> - {t('settings.webhook.startNext')}</span>
                  </div>
                  <div className="p-2 bg-bambu-dark rounded">
                    <span className="text-orange-700 dark:text-orange-400">POST</span>{' '}
                    <span className="text-white">/api/v1/webhook/printer/:id/stop</span>
                    <span className="text-bambu-gray"> - {t('settings.webhook.stopPrint')}</span>
                  </div>
                  <div className="p-2 bg-bambu-dark rounded">
                    <span className="text-red-700 dark:text-red-400">POST</span>{' '}
                    <span className="text-white">/api/v1/webhook/printer/:id/cancel</span>
                    <span className="text-bambu-gray"> - {t('settings.webhook.cancelPrint')}</span>
                  </div>
                </div>
              </CardContent>
            </Card>

            {/* The tokens moved to the Camera tab with the overlay builder that
                uses them. A status-monitor token is made there too, so the
                people who came here for one are pointed at it. */}
            <Card className="mt-4" id="card-camera-tokens-pointer">
              <CardHeader>
                <h3 className="text-base font-semibold text-white flex items-center gap-2">
                  <Video className="w-4 h-4 text-bambu-green" />
                  {t('cameraTokens.title')}
                </h3>
              </CardHeader>
              <CardContent className="space-y-3">
                <p className="text-sm text-bambu-gray">{t('settings.cameraTokensMoved')}</p>
                <Button size="sm" variant="secondary" onClick={() => openCameraCard('card-camera-tokens')}>
                  {t('settings.openCameraSettings')}
                </Button>
              </CardContent>
            </Card>
            <McpSettingsCard />
          </div>

          {/* Right Column - API Browser */}
          <div>
            <div className="mb-4">
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Globe className="w-5 h-5 text-bambu-green" />
                {t('settings.apiBrowser')}
              </h2>
              <p className="text-sm text-bambu-gray">
                {t('settings.apiBrowserDescription')}
              </p>
            </div>

            {/* API Key Input for Testing */}
            <Card className="mb-4">
              <CardContent className="py-3">
                <label className="block text-sm text-bambu-gray mb-2">{t('settings.apiKeyForTesting')}</label>
                <input
                  type="text"
                  value={testApiKey}
                  onChange={(e) => setTestApiKey(e.target.value)}
                  placeholder={t('settings.apiKeyPlaceholder')}
                  className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white font-mono text-sm focus:border-bambu-green focus:outline-none"
                />
                <p className="text-xs text-bambu-gray mt-2">
                  {t('settings.apiKeyHint')}
                </p>
              </CardContent>
            </Card>

            <APIBrowser apiKey={testApiKey} />
          </div>
        </div>
      )}
      {/* ══════ /API KEYS TAB ══════ */}

      {/* ══════ VIRTUAL PRINTER TAB ══════ */}
      {activeTab === 'virtual-printer' && (
        <VirtualPrinterList />
      )}
      {/* ══════ /VIRTUAL PRINTER TAB ══════ */}

      {/* ══════ FILAMENT TAB ══════ */}
      {activeTab === 'filament' && localSettings && (
        <>
        <div className="flex gap-1 border-b border-bambu-dark-tertiary mb-4">
          <button
            onClick={() => setFilamentSubTab('general')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              filamentSubTab === 'general'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Cylinder className="w-4 h-4" />
            {t('settings.tabs.filamentGeneral')}
          </button>
          <button
            onClick={() => setFilamentSubTab('marking')}
            className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
              filamentSubTab === 'marking'
                ? 'text-bambu-green border-bambu-green'
                : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
            }`}
          >
            <Tag className="w-4 h-4" />
            {t('settings.tabs.filamentMarking')}
          </button>
        </div>
        </>
      )}

      {activeTab === 'filament' && localSettings && filamentSubTab === 'marking' && (
        <div className="space-y-4">
          <Card id="card-label-designs">
            <CardContent>
              <LabelTemplateEditor />
            </CardContent>
          </Card>

          {/* ⚠️ Beside the designs, not inside them. A sheet is paper and says
              nothing about what goes in a cell — putting it in the design
              editor would suggest the two are bound, which is exactly the
              shape the model refuses. */}
          <Card id="card-label-sheets">
            <CardContent>
              <LabelSheetEditor />
            </CardContent>
          </Card>

          {/* Adopting a device decides that a machine in another room may
              receive our labels, so it stays admin-grade wherever it lives. */}
          {hasPermission('label_devices:manage') && (
            <Card id="card-label-devices">
              <CardHeader>
                <h2 className="text-base font-semibold text-white flex items-center gap-2">
                  <Printer className="w-4 h-4 text-bambu-green" />
                  {t('labelDevices.title')}
                </h2>
              </CardHeader>
              <CardContent>
                <LabelDevicesSettings />
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {activeTab === 'filament' && localSettings && filamentSubTab === 'general' && (
        <>
        <div className="flex flex-col lg:flex-row gap-4">
          {/* Left Column (1/3) - Mode Selector + AMS Thresholds */}
          <div className="lg:w-1/3 space-y-4">
            <SpoolmanSettings />

            <Card>
              <CardHeader>
                <h2 className="text-lg font-semibold text-white">{t('settings.filamentChecks')}</h2>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.disableFilamentWarnings')}</p>
                    <p className="text-sm text-bambu-gray">
                      {t('settings.disableFilamentWarningsDesc')}
                    </p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.disable_filament_warnings}
                      onChange={(e) => updateSetting('disable_filament_warnings', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.preferLowestFilament')}</p>
                    <p className="text-sm text-bambu-gray">
                      {t('settings.preferLowestFilamentDesc')}
                    </p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.prefer_lowest_filament ?? true}
                      onChange={(e) => updateSetting('prefer_lowest_filament', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <h2 className="text-lg font-semibold text-white">{t('settings.usageAccuracy.title')}</h2>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.zeroPoint')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.zeroPointDesc')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.runout_zero_point_enabled ?? true}
                      onChange={(e) => updateSetting('runout_zero_point_enabled', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.zeroPointArchive')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.zeroPointArchiveDesc')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={(localSettings.runout_zero_point_enabled ?? true) && (localSettings.runout_archive_spool_enabled ?? false)}
                      disabled={!(localSettings.runout_zero_point_enabled ?? true)}
                      onChange={(e) => updateSetting('runout_archive_spool_enabled', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green peer-disabled:opacity-50 peer-disabled:cursor-not-allowed"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.bidirectional')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.bidirectionalDesc')}</p>
                  </div>
                  <label className="relative inline-flex items-center cursor-pointer">
                    <input
                      type="checkbox"
                      checked={localSettings.ams_sync_bidirectional ?? true}
                      onChange={(e) => updateSetting('ams_sync_bidirectional', e.target.checked)}
                      className="sr-only peer"
                    />
                    <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                  </label>
                </div>
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.purgeGrams')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.purgeGramsDesc')}</p>
                  </div>
                  <NumberInput
                    min={0}
                    max={500}
                    value={localSettings.runout_purge_grams ?? 0}
                    onChange={(v) => updateSetting('runout_purge_grams', v)}
                    integer
                    fallback={0}
                    className="w-20 px-2 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-right"
                  />
                </div>
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <p className="text-white">{t('settings.usageAccuracy.journalRetention')}</p>
                    <p className="text-sm text-bambu-gray">{t('settings.usageAccuracy.journalRetentionDesc')}</p>
                  </div>
                  <NumberInput
                    min={1}
                    max={8760}
                    value={localSettings.usage_events_retention_hours ?? 72}
                    onChange={(v) => updateSetting('usage_events_retention_hours', v)}
                    integer
                    fallback={72}
                    className="w-20 px-2 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-right"
                  />
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <h2 className="text-lg font-semibold text-white">{t('settings.amsDisplayThresholds')}</h2>
              </CardHeader>
              <CardContent className="space-y-4">
                <p className="text-sm text-bambu-gray">
                  {t('settings.amsThresholdsDescription')}
                </p>

                {/* Humidity Thresholds */}
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-white">
                    <Droplets className="w-4 h-4 text-blue-600 dark:text-blue-400" />
                    <span className="font-medium">{t('settings.humidity')}</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.goodGreen')} ≤
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          min={0}
                          max={100}
                          value={localSettings.ams_humidity_good ?? 40}
                          onChange={(v) => updateSetting('ams_humidity_good', v)}
                          integer
                          fallback={40}
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">%</span>
                      </div>
                    </div>
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.fairOrange')} ≤
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          min={0}
                          max={100}
                          value={localSettings.ams_humidity_fair ?? 60}
                          onChange={(v) => updateSetting('ams_humidity_fair', v)}
                          integer
                          fallback={60}
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">%</span>
                      </div>
                    </div>
                  </div>
                  <p className="text-xs text-bambu-gray">
                    {t('settings.aboveFairBad')}
                  </p>
                  <p className="text-xs text-amber-700/80 dark:text-amber-400/70">
                    {t('settings.fairAlsoDryingThreshold')}
                  </p>
                </div>

                {/* Temperature Thresholds */}
                <div className="space-y-3 pt-2 border-t border-bambu-dark-tertiary">
                  <div className="flex items-center gap-2 text-white">
                    <Thermometer className="w-4 h-4 text-orange-600 dark:text-orange-400" />
                    <span className="font-medium">{t('settings.temperature')}</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.goodBlue')} ≤
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          step="0.5"
                          min={0}
                          max={60}
                          value={localSettings.ams_temp_good ?? 28}
                          onChange={(v) => updateSetting('ams_temp_good', v)}
                          fallback={28}
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">°C</span>
                      </div>
                    </div>
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t('settings.fairOrange')} ≤
                      </label>
                      <div className="flex items-center gap-2">
                        <NumberInput
                          step="0.5"
                          min={0}
                          max={60}
                          value={localSettings.ams_temp_fair ?? 35}
                          onChange={(v) => updateSetting('ams_temp_fair', v)}
                          fallback={35}
                          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                        />
                        <span className="text-bambu-gray">°C</span>
                      </div>
                    </div>
                  </div>
                  <p className="text-xs text-bambu-gray">
                    {t('settings.aboveFairHot')}
                  </p>
                  {/* The alarm's own threshold (upstream #2905): Good / Fair colour the
                      card, this sends the notification. The placeholder shows the Fair
                      value it falls back to — blank with no hint would read as "no alarm". */}
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.tempAlarmThreshold')}
                    </label>
                    <div className="flex items-center gap-2">
                      <input
                        type="number"
                        step="0.5"
                        min="0.5"
                        max="120"
                        value={localSettings.ams_temp_alarm ?? ''}
                        placeholder={String(localSettings.ams_temp_fair ?? 35)}
                        onChange={(e) => {
                          const raw = e.target.value.trim();
                          const parsed = parseFloat(raw);
                          updateSetting('ams_temp_alarm', raw === '' || Number.isNaN(parsed) ? null : parsed);
                        }}
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <span className="text-bambu-gray">°C</span>
                    </div>
                  </div>
                  {/* Warn rather than clamp: clamping a controlled input mid-keystroke
                      makes "0.5" untypeable. The backend ignores a non-positive value and
                      falls back to Fair, so say so. */}
                  {(localSettings.ams_temp_alarm ?? 1) <= 0 && (
                    <p className="text-xs text-red-600 dark:text-red-400">
                      {t('settings.tempAlarmMustBePositive')}
                    </p>
                  )}
                  <p className="text-xs text-bambu-gray">
                    {t('settings.tempAlarmSeparateFromBand')}
                  </p>
                </div>

                {/* History Retention */}
                <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                  <div className="flex items-center gap-2 text-white">
                    <Database className="w-4 h-4 text-purple-600 dark:text-purple-400" />
                    <span className="font-medium">{t('settings.historyRetention')}</span>
                  </div>
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.keepSensorHistory')}
                    </label>
                    <div className="flex items-center gap-2">
                      <NumberInput
                        min={1}
                        max={365}
                        value={localSettings.ams_history_retention_days ?? 30}
                        onChange={(v) => updateSetting('ams_history_retention_days', v)}
                        integer
                        fallback={30}
                        className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                      <span className="text-bambu-gray">{t('common.days')}</span>
                    </div>
                  </div>
                  <p className="text-xs text-bambu-gray">
                    {t('settings.historyRetentionDescription')}
                  </p>
                </div>

                {/* Queue Auto-Drying */}
                <div className="space-y-3 pt-4 border-t border-bambu-dark-tertiary">
                  <div className="flex items-center gap-2 text-white">
                    <Flame className="w-4 h-4 text-amber-600 dark:text-amber-400" />
                    <span className="font-medium">{t('settings.queueDrying')}</span>
                  </div>
                  <p className="text-xs text-bambu-gray">
                    {t('settings.queueDryingDescription')}
                  </p>
                  <div className="flex items-center justify-between">
                    <div>
                      <label className="block text-sm text-white">
                        {t('settings.queueDryingEnabled')}
                      </label>
                      <p className="text-xs text-bambu-gray mt-0.5">
                        {t('settings.queueDryingEnabledDescription')}
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={localSettings.queue_drying_enabled ?? false}
                        onChange={(e) => updateSetting('queue_drying_enabled', e.target.checked)}
                        className="sr-only peer"
                      />
                      <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                    </label>
                  </div>
                  {localSettings.queue_drying_enabled && (
                    <>
                      <div className="flex items-center justify-between">
                        <div>
                          <label className="block text-sm text-white">
                            {t('settings.queueDryingBlock')}
                          </label>
                          <p className="text-xs text-bambu-gray mt-0.5">
                            {t('settings.queueDryingBlockDescription')}
                          </p>
                        </div>
                        <label className="relative inline-flex items-center cursor-pointer">
                          <input
                            type="checkbox"
                            checked={localSettings.queue_drying_block ?? false}
                            onChange={(e) => updateSetting('queue_drying_block', e.target.checked)}
                            className="sr-only peer"
                          />
                          <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-amber-500"></div>
                        </label>
                      </div>
                    </>
                  )}
                  <div className="flex items-center justify-between">
                    <div>
                      <label className="block text-sm text-white">
                        {t('settings.ambientDryingEnabled')}
                      </label>
                      <p className="text-xs text-bambu-gray mt-0.5">
                        {t('settings.ambientDryingEnabledDescription')}
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={localSettings.ambient_drying_enabled ?? false}
                        onChange={(e) => updateSetting('ambient_drying_enabled', e.target.checked)}
                        className="sr-only peer"
                      />
                      <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                    </label>
                  </div>
                  <div className="flex items-center justify-between">
                    <div>
                      <label className="block text-sm text-white">
                        {t('settings.printDryingEnabled')}
                      </label>
                      <p className="text-xs text-bambu-gray mt-0.5">
                        {t('settings.printDryingEnabledDescription')}
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={localSettings.print_drying_enabled ?? false}
                        onChange={(e) => updateSetting('print_drying_enabled', e.target.checked)}
                        className="sr-only peer"
                      />
                      <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                    </label>
                  </div>
                  {/* Sustained-humidity wait: a property of auto-drying as a
                      whole (it covers a mid-print start with ambient off), so
                      it is not nested under the ambient switch. */}
                  <div className="flex items-center justify-between">
                    <div>
                      <label className="block text-sm text-white">
                        {t('settings.autoDryingSustainedEnabled')}
                      </label>
                      <p className="text-xs text-bambu-gray mt-0.5">
                        {t('settings.autoDryingSustainedDescription')}
                      </p>
                    </div>
                    <label className="relative inline-flex items-center cursor-pointer">
                      <input
                        type="checkbox"
                        checked={(localSettings.auto_drying_sustained_minutes ?? 15) > 0}
                        onChange={(e) => {
                          setSustainedDraft(null);
                          updateSetting('auto_drying_sustained_minutes', e.target.checked ? 15 : 0);
                        }}
                        className="sr-only peer"
                      />
                      <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                    </label>
                  </div>
                  {(localSettings.auto_drying_sustained_minutes ?? 15) > 0 && (
                    <div>
                      <label htmlFor="auto-drying-sustained-minutes" className="block text-sm text-bambu-gray mb-1">
                        {t('settings.autoDryingSustainedMinutes')}
                      </label>
                      <input
                        id="auto-drying-sustained-minutes"
                        type="number"
                        min={5}
                        max={240}
                        value={sustainedDraft ?? String(localSettings.auto_drying_sustained_minutes ?? 15)}
                        onChange={(e) => setSustainedDraft(e.target.value)}
                        onBlur={(e) => {
                          const parsed = parseInt(e.target.value, 10);
                          if (!Number.isNaN(parsed)) {
                            updateSetting('auto_drying_sustained_minutes', Math.max(5, Math.min(240, parsed)));
                          }
                          setSustainedDraft(null);
                        }}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            (e.currentTarget as HTMLInputElement).blur();
                          }
                        }}
                        className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                      />
                    </div>
                  )}
                  {/* Per-Filament Humidity Thresholds (#1605) */}
                  <div className="space-y-2">
                    <p className="text-sm text-white font-medium">{t('settings.humidityThresholds')}</p>
                    <p className="text-xs text-bambu-gray">{t('settings.humidityThresholdsDescription')}</p>
                    <div className="overflow-x-auto">
                      <table className="w-full text-xs">
                        <thead>
                          <tr className="text-bambu-gray border-b border-bambu-dark-tertiary">
                            <th className="text-left py-1.5">{t('settings.dryingFilament')}</th>
                            <th className="text-right py-1.5 pr-2">{t('settings.humidityThresholdCol')}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(() => {
                            const defaultFair = localSettings.ams_humidity_fair ?? 60;
                            const filamentTypes = ['PLA', 'PETG', 'TPU', 'ABS', 'ASA', 'PA', 'PC', 'PVA'];
                            let thresholds: Record<string, number> = {};
                            try {
                              if (localSettings.ams_humidity_thresholds) {
                                const parsed = JSON.parse(localSettings.ams_humidity_thresholds);
                                if (typeof parsed === 'object' && parsed !== null) {
                                  thresholds = parsed;
                                }
                              }
                            } catch { /* invalid → empty */ }

                            const rows: Array<{ key: string; label: string; value: number; isDefault: boolean }> = [
                              {
                                key: 'default',
                                label: t('settings.humidityThresholdDefault'),
                                value: Number(thresholds.default ?? defaultFair),
                                isDefault: true,
                              },
                              ...filamentTypes.map((fil) => ({
                                key: fil,
                                label: fil,
                                value: Number(thresholds[fil] ?? thresholds.default ?? defaultFair),
                                isDefault: false,
                              })),
                            ];

                            const commitThreshold = (key: string, raw: string) => {
                              // Empty / blank → drop the override, falling back to
                              // the default (or to ams_humidity_fair for the
                              // default row itself).
                              if (raw.trim() === '') {
                                const next = { ...thresholds };
                                delete next[key];
                                updateSetting('ams_humidity_thresholds', JSON.stringify(next));
                                return;
                              }
                              const parsed = parseInt(raw, 10);
                              if (Number.isNaN(parsed)) {
                                return;
                              }
                              const clamped = Math.max(5, Math.min(95, parsed));
                              const next = { ...thresholds, [key]: clamped };
                              updateSetting('ams_humidity_thresholds', JSON.stringify(next));
                            };

                            return rows.map((row) => {
                              // Show the draft string if the user is mid-edit;
                              // otherwise fall through to the resolved row value.
                              const draft = humidityDrafts[row.key];
                              const displayValue = draft !== undefined ? draft : String(row.value);
                              return (
                                <tr key={row.key} className="border-b border-bambu-dark-tertiary/50">
                                  <td className={`py-1.5 pr-2 font-medium ${row.isDefault ? 'text-bambu-gray italic' : 'text-white'}`}>{row.label}</td>
                                  <td className="py-1 pr-2">
                                    <div className="flex items-center justify-end gap-1">
                                      <input
                                        type="number"
                                        min={5}
                                        max={95}
                                        value={displayValue}
                                        onChange={(e) => setHumidityDrafts((prev) => ({ ...prev, [row.key]: e.target.value }))}
                                        onBlur={(e) => {
                                          commitThreshold(row.key, e.target.value);
                                          setHumidityDrafts((prev) => {
                                            const next = { ...prev };
                                            delete next[row.key];
                                            return next;
                                          });
                                        }}
                                        onKeyDown={(e) => {
                                          if (e.key === 'Enter') {
                                            (e.currentTarget as HTMLInputElement).blur();
                                          }
                                        }}
                                        className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                      />
                                      <span className="text-bambu-gray">%</span>
                                    </div>
                                  </td>
                                </tr>
                              );
                            });
                          })()}
                        </tbody>
                      </table>
                    </div>
                  </div>
                  {/* Drying Presets Table - always visible since manual drying also uses these */}
                  <div className="space-y-2">
                    <p className="text-sm text-white font-medium">{t('settings.dryingPresets')}</p>
                    <p className="text-xs text-bambu-gray">{t('settings.dryingPresetsDescription')}</p>
                    <div className="overflow-x-auto">
                      <table className="w-full text-xs">
                        <thead>
                          <tr className="text-bambu-gray border-b border-bambu-dark-tertiary">
                            <th className="text-left py-1.5">{t('settings.dryingFilament')}</th>
                            <th className="text-center py-1.5" colSpan={2}>AMS 2 Pro</th>
                            <th className="text-center py-1.5" colSpan={2}>AMS-HT</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(() => {
                            const defaults: Record<string, { n3f: number; n3s: number; n3f_hours: number; n3s_hours: number }> = {
                              PLA: { n3f: 45, n3s: 45, n3f_hours: 12, n3s_hours: 12 },
                              PETG: { n3f: 65, n3s: 65, n3f_hours: 12, n3s_hours: 12 },
                              TPU: { n3f: 65, n3s: 75, n3f_hours: 12, n3s_hours: 18 },
                              ABS: { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
                              ASA: { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
                              PA: { n3f: 65, n3s: 85, n3f_hours: 12, n3s_hours: 12 },
                              PC: { n3f: 65, n3s: 80, n3f_hours: 12, n3s_hours: 8 },
                              PVA: { n3f: 65, n3s: 85, n3f_hours: 12, n3s_hours: 18 },
                            };
                            let presets = { ...defaults };
                            try {
                              if (localSettings.drying_presets) {
                                const parsed = JSON.parse(localSettings.drying_presets);
                                if (typeof parsed === 'object' && parsed !== null) {
                                  presets = { ...defaults, ...parsed };
                                }
                              }
                            } catch { /* use defaults */ }

                            const updatePreset = (fil: string, key: string, value: number) => {
                              const updated = { ...presets, [fil]: { ...presets[fil], [key]: value } };
                              updateSetting('drying_presets', JSON.stringify(updated));
                            };

                            return Object.entries(presets).map(([fil, preset]) => (
                              <tr key={fil} className="border-b border-bambu-dark-tertiary/50">
                                <td className="py-1.5 pr-2 text-white font-medium">{fil}</td>
                                <td className="py-1 px-1">
                                  <div className="flex items-center justify-end gap-1">
                                    <NumberInput
                                      min={1}
                                      max={65}
                                      value={preset.n3f}
                                      onChange={(v) => updatePreset(fil, 'n3f', v)}
                                      integer
                                      fallback={0}
                                      className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                    />
                                    <span className="text-bambu-gray">°C</span>
                                  </div>
                                </td>
                                <td className="py-1 px-1">
                                  <div className="flex items-center gap-1">
                                    <NumberInput
                                      min={1}
                                      max={24}
                                      value={preset.n3f_hours}
                                      onChange={(v) => updatePreset(fil, 'n3f_hours', v)}
                                      integer
                                      fallback={0}
                                      className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                    />
                                    <span className="text-bambu-gray">h</span>
                                  </div>
                                </td>
                                <td className="py-1 px-1">
                                  <div className="flex items-center justify-end gap-1">
                                    <NumberInput
                                      min={1}
                                      max={85}
                                      value={preset.n3s}
                                      onChange={(v) => updatePreset(fil, 'n3s', v)}
                                      integer
                                      fallback={0}
                                      className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                    />
                                    <span className="text-bambu-gray">°C</span>
                                  </div>
                                </td>
                                <td className="py-1 px-1">
                                  <div className="flex items-center gap-1">
                                    <NumberInput
                                      min={1}
                                      max={24}
                                      value={preset.n3s_hours}
                                      onChange={(v) => updatePreset(fil, 'n3s_hours', v)}
                                      integer
                                      fallback={0}
                                      className="w-14 px-1.5 py-1 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white text-center text-xs focus:border-amber-500/50 focus:outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                                    />
                                    <span className="text-bambu-gray">h</span>
                                  </div>
                                </td>
                              </tr>
                            ));
                          })()}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </div>

              </CardContent>
            </Card>
            {hasPermission('printers:read') && <DryingSchedulesCard />}
          </div>

          {/* Right Column (2/3) - Display Name + Spool Catalog + Color Catalog */}
          <div className="lg:w-2/3 space-y-4">
            <SpoolDisplayNameSettings />
            <SpoolSortOrderSettings />
            <SpoolCatalogSettings />
            <ColorCatalogSettings />
            <KotushkinSettings />
          </div>
        </div>
        </>
      )}
      {/* ══════ /FILAMENT TAB ══════ */}

      {/* Delete API Key Confirmation */}
      {showDeleteAPIKeyConfirm !== null && (
        <ConfirmModal
          title={t('settings.deleteApiKeyTitle')}
          message={t('settings.deleteApiKeyMessage')}
          confirmText={t('settings.deleteKey')}
          variant="danger"
          onConfirm={() => {
            deleteAPIKeyMutation.mutate(showDeleteAPIKeyConfirm);
            setShowDeleteAPIKeyConfirm(null);
          }}
          onCancel={() => setShowDeleteAPIKeyConfirm(null)}
        />
      )}

      {/* Smart Plug Modal */}
      {showPlugModal && (
        <AddSmartPlugModal
          plug={editingPlug}
          onClose={() => {
            setShowPlugModal(false);
            setEditingPlug(null);
          }}
        />
      )}

      {/* Notification Modal */}
      {showNotificationModal && (
        <AddNotificationModal
          provider={editingProvider}
          onClose={() => {
            setShowNotificationModal(false);
            setEditingProvider(null);
          }}
        />
      )}

      {/* Template Editor Modal */}
      {editingTemplate && (
        <NotificationTemplateEditor
          template={editingTemplate}
          onClose={() => setEditingTemplate(null)}
        />
      )}

      {/* Notification Log Viewer */}
      {showLogViewer && (
        <NotificationLogViewer
          onClose={() => setShowLogViewer(false)}
        />
      )}

      {/* Confirm Modal: Clear Notification Logs */}
      {showClearLogsConfirm && (
        <ConfirmModal
          title={t('settings.clearNotificationLogs')}
          message={t('settings.clearLogsMessage')}
          confirmText={t('settings.clearLogs')}
          variant="warning"
          onConfirm={async () => {
            setShowClearLogsConfirm(false);
            try {
              const result = await api.clearNotificationLogs(30);
              showToast(result.message, 'success');
            } catch {
              showToast(t('settings.toast.clearLogsFailed'), 'error');
            }
          }}
          onCancel={() => setShowClearLogsConfirm(false)}
        />
      )}

      {/* Confirm Modal: Clear Local Storage */}
      {showClearStorageConfirm && (
        <ConfirmModal
          title={t('settings.resetUiPreferences')}
          message={t('settings.resetUiPreferencesMessage')}
          confirmText={t('settings.resetPreferences')}
          variant="default"
          onConfirm={() => {
            setShowClearStorageConfirm(false);
            localStorage.clear();
            showToast(t('settings.toast.uiPreferencesReset'), 'success');
            setTimeout(() => window.location.reload(), 1000);
          }}
          onCancel={() => setShowClearStorageConfirm(false)}
        />
      )}

      {/* Confirm Modal: Bulk Plug Action */}
      {showBulkPlugConfirm && (
        <ConfirmModal
          title={`Turn All Plugs ${showBulkPlugConfirm === 'on' ? 'On' : 'Off'}`}
          message={`This will turn ${showBulkPlugConfirm === 'on' ? 'ON' : 'OFF'} all ${smartPlugs?.filter(p => p.enabled).length || 0} enabled smart plugs. ${showBulkPlugConfirm === 'off' ? 'Any running printers may be affected!' : ''}`}
          confirmText={`Turn All ${showBulkPlugConfirm === 'on' ? 'On' : 'Off'}`}
          variant={showBulkPlugConfirm === 'off' ? 'danger' : 'warning'}
          onConfirm={() => {
            const action = showBulkPlugConfirm;
            setShowBulkPlugConfirm(null);
            bulkPlugActionMutation.mutate(action);
          }}
          onCancel={() => setShowBulkPlugConfirm(null)}
        />
      )}

      {showLicences && <LicencesModal onClose={() => setShowLicences(false)} />}

      {/* Release Notes Modal */}
      {showReleaseNotes && updateCheck?.release_notes && (
        <Modal
          onClose={() => setShowReleaseNotes(false)}
          labelledBy={releaseNotesHeadingId}
          header={
            <div className="min-w-0">
              <h2 id={releaseNotesHeadingId} className="text-lg font-semibold text-white">
                Release Notes - v{updateCheck.latest_version}
              </h2>
              {updateCheck.release_name && updateCheck.release_name !== updateCheck.latest_version && (
                <p className="text-sm text-bambu-gray">{updateCheck.release_name}</p>
              )}
            </div>
          }
          size="2xl"
        >
          <CardContent className="overflow-y-auto flex-1">
            <pre className="text-sm text-bambu-gray whitespace-pre-wrap font-sans">
              {updateCheck.release_notes}
            </pre>
          </CardContent>
          <div className="p-4 border-t border-bambu-dark-tertiary shrink-0 flex gap-2">
            {updateCheck.release_url && (
              <a
                href={updateCheck.release_url}
                target="_blank"
                rel="noopener noreferrer"
                className="flex-1"
              >
                <Button variant="secondary" className="w-full">
                  <ExternalLink className="w-4 h-4" />
                  View on GitHub
                </Button>
              </a>
            )}
            <Button
              onClick={() => setShowReleaseNotes(false)}
              className="flex-1"
            >
              Close
            </Button>
          </div>
        </Modal>
      )}

      {/* ══════ FAILURE DETECTION TAB (Obico AI, §19) ══════ */}
      {activeTab === 'failure-detection' && (
        <div className="space-y-4">
          <FailureDetectionSettings />
        </div>
      )}

      {/* ══════ USERS TAB ══════ */}
      {activeTab === 'users' && (
        <div className="space-y-4">
          {/* Sub-tab Navigation — wraps on a phone rather than widening the page (WS-13 E7). */}
          <div className="flex flex-wrap gap-1 border-b border-bambu-dark-tertiary">
            <button
              onClick={() => setUsersSubTab('users')}
              className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
                usersSubTab === 'users'
                  ? 'text-bambu-green border-bambu-green'
                  : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
              }`}
            >
              <Users className="w-4 h-4" />
              {t('settings.tabs.users')}
            </button>
            {isAdmin && hasPermission('settings:read') && (
            <button
              onClick={() => setUsersSubTab('email')}
              className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
                usersSubTab === 'email'
                  ? 'text-bambu-green border-bambu-green'
                  : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
              }`}
            >
              <Mail className="w-4 h-4" />
              {t('settings.tabs.emailAuth') || 'Email Authentication'}
              {advancedAuthStatus?.advanced_auth_enabled && (
                <span className="w-2 h-2 rounded-full bg-green-400" />
              )}
            </button>
            )}
            {isAdmin && hasPermission('settings:read') && (
            <button
              onClick={() => setUsersSubTab('ldap')}
              className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
                usersSubTab === 'ldap'
                  ? 'text-bambu-green border-bambu-green'
                  : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
              }`}
            >
              <Shield className="w-4 h-4" />
              {t('settings.tabs.ldap') || 'LDAP'}
              {isAdmin && hasPermission('users:create') && ldapStatus?.ldap_enabled && (
                <span className="w-2 h-2 rounded-full bg-green-400" />
              )}
            </button>
            )}
            <button
              onClick={() => setUsersSubTab('twofa')}
              className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
                usersSubTab === 'twofa'
                  ? 'text-bambu-green border-bambu-green'
                  : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
              }`}
            >
              <Lock className="w-4 h-4" />
              2FA
            </button>
            {isAdmin && (
              <button
                onClick={() => setUsersSubTab('oidc')}
                className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
                  usersSubTab === 'oidc'
                    ? 'text-bambu-green border-bambu-green'
                    : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
                }`}
              >
                <Shield className="w-4 h-4" />
                SSO / OIDC
              </button>
            )}
            {isAdmin && (
              <button
                onClick={() => setUsersSubTab('printer-access')}
                className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
                  usersSubTab === 'printer-access'
                    ? 'text-bambu-green border-bambu-green'
                    : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
                }`}
              >
                <Printer className="w-4 h-4" />
                {t('settings.printerAccess.tab')}
              </button>
            )}
            {isAdmin && (
              <button
                onClick={() => setUsersSubTab('security')}
                className={`px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px flex items-center gap-2 ${
                  usersSubTab === 'security'
                    ? 'text-bambu-green border-bambu-green'
                    : 'text-bambu-gray hover:text-gray-900 dark:hover:text-white border-transparent'
                }`}
              >
                <Shield className="w-4 h-4" />
                {t('settings.tabs.security')}
              </button>
            )}
          </div>

          {/* Users Sub-tab */}
          {usersSubTab === 'users' && (
          <>
          {/* Auth status header - auth is always on since the opt-in mode was removed. */}
          <Card>
            <CardContent className="py-4">
              <div className="flex items-center gap-3">
                <div className="w-10 h-10 rounded-full flex items-center justify-center bg-green-100 dark:bg-green-500/20">
                  <Lock className="w-5 h-5 text-green-600 dark:text-green-400" />
                </div>
                <div>
                  <h3 className="text-white font-medium">{t('settings.authentication')}</h3>
                  <p className="text-sm text-bambu-gray">
                    {t('settings.authEnabledDescription')}
                  </p>
                </div>
              </div>
            </CardContent>
          </Card>

          {/* Advanced Authentication Notice Box */}
          {advancedAuthStatus?.advanced_auth_enabled && (
            <Card className="border-blue-500/30 bg-blue-500/5">
              <CardContent className="py-4">
                <div className="flex items-start gap-3">
                  <div className="w-10 h-10 rounded-full flex items-center justify-center bg-blue-100 dark:bg-blue-500/20 flex-shrink-0">
                    <Mail className="w-5 h-5 text-blue-600 dark:text-blue-400" />
                  </div>
                  <div>
                    <h3 className="text-white font-medium">{t('settings.email.advancedAuthEnabled')}</h3>
                    <p className="text-sm text-bambu-gray">
                      {t('settings.email.advancedAuthEnabledDesc')}
                    </p>
                  </div>
                </div>
              </CardContent>
            </Card>
          )}

          {authEnabled && (
            <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
              {/* Left Column: Current User + User List */}
              <div className="space-y-4">
                {/* Session Policy (#1706, adapted) — admin ceiling on the effective
                    session lifetime (our refresh-token TTL). Presets + custom hours,
                    hard-capped at 720h (30d). Read-only for non-settings:update users. */}
                <Card id="card-session-policy" className="scroll-mt-24">
                  <CardHeader>
                    <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                      <Lock className="w-5 h-5 text-bambu-green" />
                      {t('settings.sessionPolicy.title')}
                    </h3>
                  </CardHeader>
                  <CardContent>
                    <p className="text-sm text-bambu-gray mb-4">
                      {t('settings.sessionPolicy.description')}
                    </p>
                    {(() => {
                      const sessionDisabled = !isAdmin || !hasPermission('settings:update');
                      const currentHours = localSettings?.session_max_hours ?? 720;
                      const presets: { hours: number; labelKey: string }[] = [
                        { hours: 24, labelKey: 'settings.sessionPolicy.preset24h' },
                        { hours: 168, labelKey: 'settings.sessionPolicy.preset7d' },
                        { hours: 720, labelKey: 'settings.sessionPolicy.preset30d' },
                      ];
                      return (
                        <>
                          <div className="flex flex-wrap gap-2 mb-4">
                            {presets.map((preset) => (
                              <button
                                key={preset.hours}
                                type="button"
                                disabled={sessionDisabled}
                                onClick={() => updateSetting('session_max_hours', preset.hours)}
                                className={`px-3 py-2 rounded-lg text-sm font-medium border transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${
                                  currentHours === preset.hours
                                    ? 'bg-bambu-green/20 border-bambu-green text-bambu-green'
                                    : 'bg-bambu-dark border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                                }`}
                              >
                                {t(preset.labelKey)}
                              </button>
                            ))}
                          </div>
                          <div className="flex items-center justify-between gap-3">
                            <label htmlFor="session-max-hours-input" className="text-sm text-white">
                              {t('settings.sessionPolicy.customHoursLabel')}
                            </label>
                            <div className="flex items-center gap-1">
                              <NumberInput
                                id="session-max-hours-input"
                                min={1}
                                max={720}
                                step={1}
                                disabled={!isAdmin || !hasPermission('settings:update') || (sessionDisabled)}
                                value={currentHours}
                                onChange={(v) => updateSetting('session_max_hours', v)}
                                integer
                                className="w-24 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-center disabled:opacity-50 disabled:cursor-not-allowed"
                              />
                              <span className="text-bambu-gray text-sm">
                                {t('settings.sessionPolicy.hoursSuffix')}
                              </span>
                            </div>
                          </div>
                          {currentHours > 168 && (
                            <div className="mt-4 flex items-start gap-2 rounded-lg bg-yellow-500/10 border border-yellow-500/30 p-3">
                              <AlertTriangle className="w-5 h-5 text-yellow-500 flex-shrink-0 mt-0.5" />
                              <p className="text-sm text-yellow-200/90">
                                {t('settings.sessionPolicy.warning')}
                              </p>
                            </div>
                          )}
                        </>
                      );
                    })()}
                  </CardContent>
                </Card>

                {/* Current User Card */}
                {user && (
                  <Card>
                    <CardHeader>
                      <div className="flex items-center justify-between">
                        <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                          <Users className="w-5 h-5 text-bambu-green" />
                          {t('settings.currentUser')}
                        </h3>
                        {user.auth_source !== 'ldap' && (
                        <Button size="sm" variant="ghost" onClick={() => setShowChangePasswordModal(true)}>
                          <Key className="w-4 h-4" />
                          {t('settings.changePassword')}
                        </Button>
                        )}
                      </div>
                    </CardHeader>
                    <CardContent>
                      <div className="flex items-center justify-between">
                        <div>
                          <p className="text-white font-medium text-lg">{user.username}</p>
                          <div className="flex flex-wrap gap-1 mt-2">
                            {user.is_admin && (
                              <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-300">
                                {t('settings.admin')}
                              </span>
                            )}
                            {user.groups?.map(group => (
                              <span
                                key={group.id}
                                className={`px-2 py-0.5 rounded-full text-xs font-medium ${
                                  group.name === 'Administrators'
                                    ? 'bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-300'
                                    : group.name === 'Operators'
                                    ? 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300'
                                    : group.name === 'Viewers'
                                    ? 'bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-300'
                                    : 'bg-gray-500/20 text-gray-300'
                                }`}
                              >
                                {getGroupName(group.name, t)}
                              </span>
                            ))}
                          </div>
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                )}

                {/* User List */}
                <Card>
                  <CardHeader>
                    <div className="flex items-center justify-between">
                      <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                        <Users className="w-5 h-5 text-bambu-green" />
                        {t('settings.users')}
                      </h3>
                      {hasPermission('users:create') && (
                        <Button
                          size="sm"
                          onClick={() => {
                            setShowCreateUserModal(true);
                            setCreateUserAuthSource('local');
                            setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
                          }}
                        >
                          <Plus className="w-4 h-4" />
                          {t('settings.addUser')}
                        </Button>
                      )}
                    </div>
                  </CardHeader>
                  <CardContent>
                    {usersLoading ? (
                      <div className="flex items-center justify-center py-8">
                        <Loader2 className="w-6 h-6 text-bambu-green animate-spin" />
                      </div>
                    ) : usersData.length === 0 ? (
                      <p className="text-center text-bambu-gray py-8">{t('settings.noUsersFound')}</p>
                    ) : (
                      <div className="divide-y divide-bambu-dark-tertiary">
                        {usersData.map((userItem) => (
                          <div key={userItem.id} className="py-3 flex items-center justify-between">
                            <div className="flex-1 min-w-0">
                              <p className="text-white font-medium truncate">{userItem.username}</p>
                              <div className="flex flex-wrap gap-1 mt-1">
                                {userItem.auth_source === 'ldap' && (
                                  <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-cyan-100 dark:bg-cyan-500/20 text-cyan-700 dark:text-cyan-300">
                                    LDAP
                                  </span>
                                )}
                                {userItem.is_admin && (
                                  <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-300">
                                    {t('settings.admin')}
                                  </span>
                                )}
                                {userItem.groups?.map(group => (
                                  <span
                                    key={group.id}
                                    className={`px-2 py-0.5 rounded-full text-xs font-medium ${
                                      group.name === 'Administrators'
                                        ? 'bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-300'
                                        : group.name === 'Operators'
                                        ? 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300'
                                        : group.name === 'Viewers'
                                        ? 'bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-300'
                                        : 'bg-gray-500/20 text-gray-300'
                                    }`}
                                  >
                                    {getGroupName(group.name, t)}
                                  </span>
                                ))}
                              </div>
                            </div>
                            <div className="flex items-center gap-1 ml-4">
                              {hasPermission('users:update') && (
                                <Button size="sm" variant="ghost" onClick={() => startEditUser(userItem)}>
                                  <Edit2 className="w-4 h-4" />
                                </Button>
                              )}
                              {hasPermission('users:delete') && userItem.id !== user?.id && (
                                <Button size="sm" variant="ghost" aria-label={`${t('settings.deleteUserTitle')}: ${userItem.username}`} onClick={() => handleDeleteUserClick(userItem.id)}>
                                  <Trash2 className="w-4 h-4" />
                                </Button>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </CardContent>
                </Card>
              </div>

              {/* Right Column: Groups */}
              <div>
                <Card>
                  <CardHeader>
                    <div className="flex items-center justify-between">
                      <h3 className="text-lg font-semibold text-white flex items-center gap-2">
                        <Shield className="w-5 h-5 text-bambu-green" />
                        {t('settings.groups')}
                      </h3>
                      {hasPermission('groups:create') && (
                        <Button
                          size="sm"
                          onClick={() => navigate('/groups/new')}
                        >
                          <Plus className="w-4 h-4" />
                          {t('settings.addGroup')}
                        </Button>
                      )}
                    </div>
                  </CardHeader>
                  <CardContent>
                    {groupsLoading ? (
                      <div className="flex items-center justify-center py-8">
                        <Loader2 className="w-6 h-6 text-bambu-green animate-spin" />
                      </div>
                    ) : groupsData.length === 0 ? (
                      <p className="text-center text-bambu-gray py-8">{t('settings.noGroupsFound')}</p>
                    ) : (
                      <div className="divide-y divide-bambu-dark-tertiary">
                        {groupsData.map((group) => (
                          <div key={group.id} className="py-3">
                            <div className="flex items-center justify-between">
                              <div className="flex items-center gap-2">
                                <Shield
                                  className={`w-4 h-4 ${
                                    group.name === 'Administrators'
                                      ? 'text-purple-600 dark:text-purple-400'
                                      : group.name === 'Operators'
                                      ? 'text-blue-600 dark:text-blue-400'
                                      : group.name === 'Viewers'
                                      ? 'text-green-600 dark:text-green-400'
                                      : 'text-bambu-gray'
                                  }`}
                                />
                                <span className="text-white font-medium">{getGroupName(group.name, t)}</span>
                                {group.is_system && (
                                  <span className="px-2 py-0.5 rounded text-xs bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400">
                                    {t('settings.systemLabel')}
                                  </span>
                                )}
                              </div>
                              <div className="flex items-center gap-1">
                                {hasPermission('groups:update') && (
                                  <Button size="sm" variant="ghost" onClick={() => navigate(`/groups/${group.id}/edit`)}>
                                    <Edit2 className="w-4 h-4" />
                                  </Button>
                                )}
                                {hasPermission('groups:delete') && !group.is_system && (
                                  <Button size="sm" variant="ghost" onClick={() => setDeleteGroupId(group.id)}>
                                    <Trash2 className="w-4 h-4" />
                                  </Button>
                                )}
                              </div>
                            </div>
                            <p className="text-sm text-bambu-gray ml-6">
                              {getGroupDescription(group.name, group.description, t) || t('settings.noDescription')}
                            </p>
                            <div className="flex items-center gap-4 mt-2 ml-6 text-xs text-bambu-gray">
                              <span>{t('settings.userCount', { count: group.user_count })}</span>
                              <span>{t('settings.permissionCount', { count: group.permissions.length })}</span>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </CardContent>
                </Card>
              </div>
            </div>
          )}

          </>
          )}

          {/* Email Auth Sub-tab */}
          {usersSubTab === 'email' && isAdmin && hasPermission('settings:read') && (
            <div className="max-w-2xl">
              <EmailSettings />
            </div>
          )}

          {usersSubTab === 'ldap' && isAdmin && hasPermission('settings:read') && (
            <div className="max-w-2xl">
              <LDAPSettings />
            </div>
          )}

          {usersSubTab === 'twofa' && (
            <div className="max-w-2xl">
              <TwoFactorSettings />
            </div>
          )}

          {usersSubTab === 'oidc' && isAdmin && (
            <div className="max-w-3xl space-y-4">
              <Card>
                <CardContent className="space-y-3 p-4">
                  <label className="flex items-start gap-3 cursor-pointer">
                    <input disabled={!isAdmin || !hasPermission('settings:update')}
                      type="checkbox"
                      checked={localSettings.local_login_enabled === false}
                      onChange={(e) => updateSetting('local_login_enabled', !e.target.checked)}
                      className="accent-bambu-green mt-1 h-4 w-4 rounded border-bambu-dark-tertiary bg-bambu-dark-secondary text-bambu-green focus:ring-bambu-green/50 cursor-pointer"
                    />
                    <div>
                      <p className="text-sm font-medium text-white">{t('settings.localLogin.disable')}</p>
                      <p className="text-xs text-bambu-gray mt-0.5">{t('settings.localLogin.disableHint')}</p>
                    </div>
                  </label>
                </CardContent>
              </Card>
              <OIDCProviderSettings />
            </div>
          )}

          {usersSubTab === 'printer-access' && isAdmin && <PrinterAccessSettings initialPrinterId={accessPrinterId} />}

          {usersSubTab === 'security' && isAdmin && (
            <div className="max-w-2xl">
              <SecurityStatusCard />
            </div>
          )}
        </div>
      )}
      {/* ══════ /USERS TAB ══════ */}

      {/* Create User Modal */}
      {showCreateUserModal && !advancedAuthStatus?.advanced_auth_enabled && (
        <Modal
          onClose={() => {
            setShowCreateUserModal(false);
            setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
          }}
          title={t('settings.createUser')}
          icon={<Users className="w-5 h-5 text-bambu-green" />}
          size="md"
        >
          <CardContent>
            {/* Local / LDAP tab toggle — only when LDAP is enabled.
                Upstream Bambuddy #1298. When LDAP tab is active the rest
                of the local-create form is hidden and replaced by the
                directory picker; the picker calls our onSuccess handler
                to close the modal + invalidate the users query. */}
            {isAdmin && hasPermission('users:create') && ldapStatus?.ldap_enabled && (
              <div className="flex gap-2 mb-4 border-b border-bambu-dark-tertiary">
                <button
                  type="button"
                  onClick={() => setCreateUserAuthSource('local')}
                  className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
                    createUserAuthSource === 'local'
                      ? 'border-bambu-green text-white'
                      : 'border-transparent text-bambu-gray hover:text-white'
                  }`}
                >
                  {t('users.modal.tabLocal')}
                </button>
                <button
                  type="button"
                  onClick={() => setCreateUserAuthSource('ldap')}
                  className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
                    createUserAuthSource === 'ldap'
                      ? 'border-bambu-green text-white'
                      : 'border-transparent text-bambu-gray hover:text-white'
                  }`}
                >
                  {t('users.modal.tabLdap')}
                </button>
              </div>
            )}

            {isAdmin && hasPermission('users:create') && createUserAuthSource === 'ldap' ? (
              <LdapUserPicker
                onSuccess={() => {
                  setShowCreateUserModal(false);
                  setCreateUserAuthSource('local');
                  queryClient.invalidateQueries({ queryKey: ['users'] });
                }}
              />
            ) : (
            <>
            <div className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-white mb-2">{t('settings.username')}</label>
                <input
                  type="text"
                  value={userFormData.username}
                  onChange={(e) => setUserFormData({ ...userFormData, username: e.target.value })}
                  className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
                  placeholder={t('settings.enterUsername')}
                  autoComplete="username"
                />
              </div>
              {/* Email is optional here and required in advanced-auth mode,
                  where the generated password is mailed out. The field was
                  missing entirely even though the form state and the create
                  mutation both already carried it. */}
              <div>
                <label className="block text-sm font-medium text-white mb-2">{t('users.form.email')}</label>
                <input
                  type="email"
                  value={userFormData.email}
                  onChange={(e) => setUserFormData({ ...userFormData, email: e.target.value })}
                  className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
                  placeholder={t('users.form.emailPlaceholder')}
                  autoComplete="email"
                />
              </div>
              <PasswordField
                label={t('settings.password')}
                value={userFormData.password ?? ''}
                onChange={(password) => setUserFormData({ ...userFormData, password })}
                placeholder={t('settings.enterPassword')}
                showRules
              />
              <PasswordField
                label={t('settings.confirmPassword')}
                value={userFormData.confirmPassword}
                onChange={(confirmPassword) => setUserFormData({ ...userFormData, confirmPassword })}
                placeholder={t('settings.confirmPasswordPlaceholder')}
                mustMatch={userFormData.password ?? ''}
              />
              <div>
                <label className="block text-sm font-medium text-white mb-2">{t('settings.groups')}</label>
                <div className="space-y-2 max-h-40 overflow-y-auto p-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg">
                  {groupsData.map(group => (
                    <label
                      key={group.id}
                      className="flex items-center gap-3 px-2 py-1.5 rounded hover:bg-bambu-dark-tertiary cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={userFormData.group_ids.includes(group.id)}
                        onChange={() => toggleUserGroup(group.id)}
                        className="accent-bambu-green w-4 h-4 rounded border-bambu-gray text-bambu-green focus:ring-bambu-green focus:ring-offset-0 bg-bambu-dark"
                      />
                      <span className="text-sm text-white">{getGroupName(group.name, t)}</span>
                      {group.is_system && (
                        <span className="text-xs text-yellow-700 dark:text-yellow-400">{t('settings.systemBadge')}</span>
                      )}
                    </label>
                  ))}
                  {groupsData.length === 0 && (
                    <p className="text-sm text-bambu-gray">{t('settings.noGroupsAvailable')}</p>
                  )}
                </div>
              </div>
            </div>
            {/* The password rules answer for themselves inside PasswordField;
                this covers the fields that are merely still empty. */}
            <SubmitBlockedHint
              missing={[
                ...(!userFormData.username ? [t('settings.username')] : []),
                ...(!userFormData.password ? [t('settings.password')] : []),
              ]}
            />
            <div className="mt-2 flex justify-end gap-3">
              <Button
                variant="secondary"
                onClick={() => {
                  setShowCreateUserModal(false);
                  setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
                }}
              >
                {t('common.cancel')}
              </Button>
              <Button
                onClick={handleCreateUser}
                disabled={createUserMutation.isPending || !userFormData.username || !userFormData.password || userFormData.password !== userFormData.confirmPassword || !isPasswordValid(userFormData.password)}
              >
                {createUserMutation.isPending ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" />
                    {t('settings.creating')}
                  </>
                ) : (
                  <>
                    <Plus className="w-4 h-4" />
                    {t('settings.createUser')}
                  </>
                )}
              </Button>
            </div>
            </>
            )}
          </CardContent>
        </Modal>
      )}

      {/* Create User Modal - Advanced Authentication */}
      {showCreateUserModal && advancedAuthStatus?.advanced_auth_enabled && (
        <CreateUserAdvancedAuthModal
          formData={userFormData}
          setFormData={setUserFormData}
          groups={groupsData}
          onClose={() => {
            setShowCreateUserModal(false);
            setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
          }}
          onCreate={handleCreateUser}
          isCreating={createUserMutation.isPending}
          isCreateButtonDisabled={createUserMutation.isPending || !userFormData.username || !userFormData.email}
          missingFields={[
            ...(!userFormData.username ? [t('users.form.username')] : []),
            ...(!userFormData.email ? [t('users.form.email') || 'Email'] : []),
          ]}
        />
      )}

      {/* Edit User Modal */}
      {showEditUserModal && editingUserId !== null && (
        <Modal
          onClose={() => {
            setShowEditUserModal(false);
            setEditingUserId(null);
            setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
          }}
          title={t('settings.editUser')}
          icon={<Edit2 className="w-5 h-5 text-bambu-green" />}
          size="md"
        >
          <CardContent>
            <div className="space-y-4">
              {/* Username Field */}
              <div>
                <label className="block text-sm font-medium text-white mb-2">
                  {t('settings.username')} {advancedAuthStatus?.advanced_auth_enabled && <span className="text-red-700 dark:text-red-400">*</span>}
                </label>
                <input
                  type="text"
                  value={userFormData.username}
                  onChange={(e) => setUserFormData({ ...userFormData, username: e.target.value })}
                  className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
                  placeholder={t('settings.enterUsername')}
                  autoComplete="username"
                />
              </div>

              {/* Email Field */}
              <div>
                <label className="block text-sm font-medium text-white mb-2">
                  {t('users.form.email') || 'Email'} {advancedAuthStatus?.advanced_auth_enabled ? <span className="text-red-700 dark:text-red-400">*</span> : <span className="text-bambu-gray font-normal">({t('users.form.optional') || 'optional'})</span>}
                </label>
                <input
                  type="email"
                  value={userFormData.email}
                  onChange={(e) => setUserFormData({ ...userFormData, email: e.target.value })}
                  className="w-full px-4 py-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:outline-none focus:ring-2 focus:ring-bambu-green/50 focus:border-bambu-green transition-colors"
                  placeholder={t('users.form.emailPlaceholder') || 'user@example.com'}
                  required={advancedAuthStatus?.advanced_auth_enabled}
                />
              </div>

              {/* Password Fields - only show when Advanced Auth is disabled */}
              {!advancedAuthStatus?.advanced_auth_enabled && (
                <>
                  {/* Blank means "keep the current password", so the rules
                      only speak once something has been typed — which is what
                      PasswordField does with an empty value. */}
                  <PasswordField
                    label={`${t('users.form.password') || 'Password'} (${t('users.form.leaveBlankToKeep') || 'leave blank to keep current'})`}
                    value={userFormData.password ?? ''}
                    onChange={(password) => setUserFormData({ ...userFormData, password, confirmPassword: '' })}
                    placeholder={t('settings.enterNewPassword')}
                    showRules
                  />
                  {userFormData.password && (
                    <PasswordField
                      label={t('settings.confirmPassword')}
                      value={userFormData.confirmPassword}
                      onChange={(confirmPassword) => setUserFormData({ ...userFormData, confirmPassword })}
                      placeholder={t('settings.confirmNewPassword')}
                      mustMatch={userFormData.password ?? ''}
                    />
                  )}
                </>
              )}

              {/* Info box about auto-generated password when Advanced Auth is enabled */}
              {advancedAuthStatus?.advanced_auth_enabled && (
                <div className="bg-bambu-dark-secondary/50 border border-bambu-green/20 rounded-lg p-3 space-y-3">
                  <p className="text-sm text-bambu-gray">
                    {t('users.form.passwordManagedByAdvancedAuth') || 'Password is managed by Advanced Authentication. Use "Reset Password" to send a new password to the user via email.'}
                  </p>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => editingUserId && resetPasswordMutation.mutate(editingUserId)}
                    disabled={resetPasswordMutation.isPending || !userFormData.email}
                    className="w-full"
                  >
                    {resetPasswordMutation.isPending ? (
                      <>
                        <Loader2 className="w-4 h-4 animate-spin" />
                        {t('users.form.resettingPassword') || 'Resetting Password...'}
                      </>
                    ) : (
                      <>
                        <RotateCcw className="w-4 h-4" />
                        {t('users.form.resetPassword') || 'Reset Password'}
                      </>
                    )}
                  </Button>
                </div>
              )}

              {/* Groups Field */}
              <div>
                <label className="block text-sm font-medium text-white mb-2">{t('users.form.groups') || 'Groups'}</label>
                <div className="space-y-2 max-h-40 overflow-y-auto p-2 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg">
                  {groupsData.map(group => (
                    <label
                      key={group.id}
                      className="flex items-center gap-3 px-2 py-1.5 rounded hover:bg-bambu-dark-tertiary cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={userFormData.group_ids.includes(group.id)}
                        onChange={() => toggleUserGroup(group.id)}
                        className="accent-bambu-green w-4 h-4 rounded border-bambu-gray text-bambu-green focus:ring-bambu-green focus:ring-offset-0 bg-bambu-dark"
                      />
                      <span className="text-sm text-white">{getGroupName(group.name, t)}</span>
                      {group.is_system && (
                        <span className="text-xs text-yellow-700 dark:text-yellow-400">({t('users.system') || 'System'})</span>
                      )}
                    </label>
                  ))}
                </div>
              </div>
            </div>
            <SubmitBlockedHint
              missing={[
                ...(!userFormData.username ? [t('users.form.username')] : []),
                ...(advancedAuthStatus?.advanced_auth_enabled && !userFormData.email
                  ? [t('users.form.email') || 'Email']
                  : []),
              ]}
            />
            <div className="mt-2 flex justify-end gap-3">
              <Button
                variant="secondary"
                onClick={() => {
                  setShowEditUserModal(false);
                  setEditingUserId(null);
                  setUserFormData({ username: '', password: '', email: '', confirmPassword: '', role: 'user', group_ids: [] });
                }}
              >
                {t('users.modal.cancel') || 'Cancel'}
              </Button>
              <Button
                onClick={() => handleUpdateUser(editingUserId)}
                disabled={
                  updateUserMutation.isPending ||
                  !userFormData.username ||
                  (advancedAuthStatus?.advanced_auth_enabled && !userFormData.email) ||
                  Boolean(!advancedAuthStatus?.advanced_auth_enabled && userFormData.password && (userFormData.password !== userFormData.confirmPassword || !isPasswordValid(userFormData.password)))
                }
              >
                {updateUserMutation.isPending ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" />
                    {t('users.modal.saving') || 'Saving...'}
                  </>
                ) : (
                  <>
                    <Save className="w-4 h-4" />
                    {t('users.modal.saveChanges') || 'Save Changes'}
                  </>
                )}
              </Button>
            </div>
          </CardContent>
        </Modal>
      )}

      {/* Delete User Confirmation Modal */}
      {deleteUserId !== null && (
        <Modal
          onClose={() => {
            setDeleteUserId(null);
            setDeleteUserItemCounts(null);
          }}
          hideClose
          ariaLabel={t('settings.deleteUserTitle')}
          size="md"
        >
          <CardHeader>
            <div className="flex items-center gap-2 text-red-700 dark:text-red-400">
              <Trash2 className="w-5 h-5" />
              <h3 className="text-lg font-semibold">{t('settings.deleteUserTitle')}</h3>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            {deleteUserLoading ? (
              <div className="flex items-center justify-center py-4">
                <div className="animate-spin rounded-full h-6 w-6 border-2 border-bambu-green border-t-transparent" />
              </div>
            ) : deleteUserItemCounts && (deleteUserItemCounts.archives + deleteUserItemCounts.queue_items + deleteUserItemCounts.library_files + deleteUserItemCounts.auto_queue_items > 0) ? (
              <>
                <p className="text-white">{t('settings.userHasCreated')}</p>
                <ul className="list-disc list-inside text-bambu-gray space-y-1">
                  {deleteUserItemCounts.archives > 0 && (
                    <li>{deleteUserItemCounts.archives} archive{deleteUserItemCounts.archives !== 1 ? 's' : ''}</li>
                  )}
                  {deleteUserItemCounts.queue_items > 0 && (
                    <li>{deleteUserItemCounts.queue_items} queue item{deleteUserItemCounts.queue_items !== 1 ? 's' : ''}</li>
                  )}
                  {deleteUserItemCounts.library_files > 0 && (
                    <li>{deleteUserItemCounts.library_files} library file{deleteUserItemCounts.library_files !== 1 ? 's' : ''}</li>
                  )}
                </ul>
                {deleteUserItemCounts.auto_queue_items > 0 && <p className="text-bambu-gray text-sm">{t('settings.userAutoQueueCount', { count: deleteUserItemCounts.auto_queue_items })}</p>}
                <p className="text-bambu-gray text-sm">{t('settings.userItemsQuestion')}</p>
                <div className="flex flex-col gap-2">
                  <Button
                    variant="danger"
                    onClick={() => deleteUserMutation.mutate({ id: deleteUserId, deleteItems: true })}
                    disabled={deleteUserMutation.isPending}
                    className="justify-center"
                  >
                    {t('settings.deleteUserAndItems')}
                  </Button>
                  <Button
                    variant="secondary"
                    onClick={() => deleteUserMutation.mutate({ id: deleteUserId, deleteItems: false })}
                    disabled={deleteUserMutation.isPending}
                    className="justify-center"
                  >
                    {t('settings.deleteUserKeepItems')}
                  </Button>
                  <Button
                    variant="ghost"
                    onClick={() => {
                      setDeleteUserId(null);
                      setDeleteUserItemCounts(null);
                    }}
                    disabled={deleteUserMutation.isPending}
                    className="justify-center"
                  >
                    {t('common.cancel')}
                  </Button>
                </div>
              </>
            ) : (
              <>
                <p className="text-white">{t('settings.deleteUserConfirm')}</p>
                <p className="text-bambu-gray text-sm">{t('settings.actionCannotBeUndone')}</p>
                <div className="flex gap-2 justify-end">
                  <Button
                    variant="ghost"
                    onClick={() => {
                      setDeleteUserId(null);
                      setDeleteUserItemCounts(null);
                    }}
                    disabled={deleteUserMutation.isPending}
                  >
                    {t('common.cancel')}
                  </Button>
                  <Button
                    variant="danger"
                    onClick={() => deleteUserMutation.mutate({ id: deleteUserId, deleteItems: false })}
                    disabled={deleteUserMutation.isPending}
                  >
                    {t('settings.deleteUserTitle')}
                  </Button>
                </div>
              </>
            )}
          </CardContent>
        </Modal>
      )}

      {/* Delete Group Confirmation Modal */}
      {deleteGroupId !== null && (
        <ConfirmModal
          title={t('settings.deleteGroupTitle')}
          message={t('settings.deleteGroupMessage')}
          confirmText={t('settings.deleteGroup')}
          variant="danger"
          onConfirm={() => {
            deleteGroupMutation.mutate(deleteGroupId);
            setDeleteGroupId(null);
          }}
          onCancel={() => setDeleteGroupId(null)}
        />
      )}

      {/* ══════ BACKUP TAB ══════ */}
      {activeTab === 'backup' && isAdmin && (
        <GitBackupSettings />
      )}
      {/* ══════ /BACKUP TAB ══════ */}

      {/* Change Password Modal */}
      {/* Macro Add/Edit Modal */}
      {showMacroModal && (
        <Modal
          onClose={() => { setShowMacroModal(false); setEditingMacro(null); }}
          labelledBy={macroHeadingId}
          header={
            <>
              <Code className="w-5 h-5 text-amber-600 dark:text-amber-400" />
              <h2 id={macroHeadingId} className="text-lg font-semibold text-white">
                {editingMacro ? t('settings.editMacro') : t('settings.addMacro')}
              </h2>
              {editingMacro && !editingMacro.is_custom && (
                <span className="text-xs text-bambu-gray flex items-center gap-1">
                  <Lock className="w-3 h-3" />
                  {t('settings.macroBuiltIn')}
                </span>
              )}
            </>
          }
          size="5xl"
        >
          <CardContent>
            <div className="flex flex-col lg:flex-row gap-4">
              {/* Left - metadata */}
              <div className="lg:w-1/4 space-y-3">
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroName')}</label>
                  <input
                    type="text"
                    value={macroForm.name}
                    onChange={(e) => setMacroForm(prev => ({ ...prev, name: e.target.value }))}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm"
                  />
                </div>
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroDescription')}</label>
                  <textarea
                    value={macroForm.description ?? ''}
                    onChange={(e) => setMacroForm(prev => ({ ...prev, description: e.target.value || null }))}
                    rows={3}
                    placeholder={t('settings.macroDescriptionPlaceholder')}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm resize-none"
                  />
                </div>
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroEvent')}</label>
                  <Select
                    className="w-full"
                    value={macroForm.event}
                    onChange={(e) => setMacroForm(prev => ({ ...prev, event: e.target.value }))}
                  >
                    {macroMeta?.events ? (
                      Object.entries(macroMeta.events).map(([code, label]) => (
                        <option key={code} value={code}>
                          {t(`settings.macroEvents.${code}`, { defaultValue: label })}
                        </option>
                      ))
                    ) : (
                      <>
                        <option value="swap_mode_start">{t('settings.macroEvents.swap_mode_start')}</option>
                        <option value="swap_mode_change_table">{t('settings.macroEvents.swap_mode_change_table')}</option>
                      </>
                    )}
                  </Select>
                </div>
                {macroForm.event === 'layer_reached' && (
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroTriggerLayer')}</label>
                    <NumberInput
                      min={1}
                      value={macroForm.trigger_layer ?? 1}
                      onChange={(v) => setMacroForm(prev => ({
                        ...prev,
                        trigger_layer: v,
                      }))}
                      integer
                      fallback={1}
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm"
                    />
                    <p className="text-xs text-bambu-gray mt-1">{t('settings.macroTriggerLayerHint')}</p>
                  </div>
                )}
                {/* Action-type selector: gcode (default, sends gcode to printer) vs
                    mqtt_action (invokes a named MQTT command like chamber_light). */}
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroActionType')}</label>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => setMacroForm(prev => ({
                        ...prev,
                        action_type: 'gcode',
                        mqtt_action: null,
                      }))}
                      className={`flex-1 px-3 py-2 rounded-lg border text-sm transition-colors ${
                        (macroForm.action_type ?? 'gcode') === 'gcode'
                          ? 'border-bambu-green bg-bambu-green/10 text-bambu-green'
                          : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                      }`}
                    >
                      {t('settings.macroActionTypeGcode')}
                    </button>
                    <button
                      type="button"
                      onClick={() => setMacroForm(prev => ({
                        ...prev,
                        action_type: 'mqtt_action',
                        mqtt_action: prev.mqtt_action ?? (macroMeta?.mqtt_actions?.[0]?.id ?? null),
                      }))}
                      className={`flex-1 px-3 py-2 rounded-lg border text-sm transition-colors ${
                        macroForm.action_type === 'mqtt_action'
                          ? 'border-bambu-green bg-bambu-green/10 text-bambu-green'
                          : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                      }`}
                    >
                      {t('settings.macroActionTypeMqtt')}
                    </button>
                  </div>
                </div>
                {macroForm.action_type === 'mqtt_action' && (
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroMqttAction')}</label>
                    <Select
                      className="w-full"
                      value={macroForm.mqtt_action ?? ''}
                      onChange={(e) => {
                        const nextId = e.target.value || null;
                        const nextSpec = (macroMeta?.mqtt_actions ?? []).find(a => a.id === nextId)?.param ?? null;
                        setMacroForm(prev => ({
                          ...prev,
                          mqtt_action: nextId,
                          mqtt_action_param: nextSpec?.default ?? null,
                        }));
                      }}
                    >
                      {(macroMeta?.mqtt_actions ?? []).map((a) => (
                        <option key={a.id} value={a.id}>
                          {t(`settings.mqttActions.${a.i18n_key}`, { defaultValue: a.label })}
                        </option>
                      ))}
                    </Select>
                  </div>
                )}
                {/* The parameter control is described by the server, so this
                    block never learns that print_speed in particular has four
                    levels — a new action with a value renders here for free. */}
                {(() => {
                  if (macroForm.action_type !== 'mqtt_action') return null;
                  const spec = (macroMeta?.mqtt_actions ?? []).find(a => a.id === macroForm.mqtt_action)?.param;
                  if (!spec) return null;
                  return (
                    <div>
                      <label className="block text-sm text-bambu-gray mb-1">
                        {t(`settings.mqttActionParams.${spec.i18n_key}`, { defaultValue: spec.i18n_key })}
                      </label>
                      <Select
                        className="w-full"
                        value={macroForm.mqtt_action_param ?? spec.default ?? ''}
                        onChange={(e) => setMacroForm(prev => ({ ...prev, mqtt_action_param: e.target.value }))}
                      >
                        {spec.choices.map((c) => (
                          <option key={c.value} value={c.value}>
                            {t(`settings.mqttActionValues.${c.i18n_key}`, { defaultValue: c.label })}
                          </option>
                        ))}
                      </Select>
                    </div>
                  );
                })()}
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">
                    {t('settings.macroDelaySeconds')}
                  </label>
                  <NumberInput
                    min={0}
                    max={3600}
                    value={macroForm.delay_seconds ?? 0}
                    onChange={(v) => setMacroForm(prev => ({
                      ...prev,
                      delay_seconds: v,
                    }))}
                    integer
                    fallback={0}
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none text-sm"
                  />
                  <p className="text-xs text-bambu-gray mt-1">{t('settings.macroDelayHint')}</p>
                </div>
                <div className="space-y-1">
                  <label className="block text-sm text-bambu-gray">{t('settings.macroModel')}</label>
                  <div className="flex flex-wrap gap-1 mb-1.5">
                    {macroForm.printer_models.map(code => (
                      <span key={code} className="text-xs px-1.5 py-0.5 bg-bambu-dark-tertiary text-white rounded flex items-center gap-1">
                        {code === '*' ? t('settings.macroAllModels') : (macroMeta?.printer_models?.[code] || code)}
                        <button
                          type="button"
                          onClick={() => setMacroForm(prev => ({
                            ...prev,
                            printer_models: prev.printer_models.filter(m => m !== code),
                          }))}
                          className="hover:text-red-600 dark:hover:text-red-400 transition-colors"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </span>
                    ))}
                  </div>
                  <Select
                    size="sm"
                    className="w-full"
                    value=""
                    onChange={(e) => {
                      const val = e.target.value;
                      if (!val) return;
                      setMacroForm(prev => {
                        if (val === '*') return { ...prev, printer_models: ['*'] };
                        const without_wildcard = prev.printer_models.filter(m => m !== '*');
                        if (without_wildcard.includes(val)) return prev;
                        return { ...prev, printer_models: [...without_wildcard, val] };
                      });
                    }}
                  >
                    <option value="">{t('settings.macroAddModel')}</option>
                    <option value="*" disabled={macroForm.printer_models.includes('*')}>{t('settings.macroAllModels')}</option>
                    {macroMeta?.printer_models && Object.entries(macroMeta.printer_models).filter(([code]) => code !== '*').map(([code, name]) => (
                      <option key={code} value={code} disabled={macroForm.printer_models.includes(code) || macroForm.printer_models.includes('*')}>
                        {name}
                      </option>
                    ))}
                  </Select>
                </div>
                {/* Swap-only toggle is only relevant for swap events. Other
                    event types (e.g. print_started) get their own trigger path
                    and should not be gated on swap mode. */}
                {macroMeta?.swap_events?.includes(macroForm.event) && (
                  <div className="flex items-center justify-between">
                    <label className="text-sm text-white">{t('settings.macroSwapOnly')}</label>
                    <Toggle
                      checked={macroForm.swap_mode_only}
                      onChange={(checked) => setMacroForm(prev => ({ ...prev, swap_mode_only: checked }))}
                    />
                  </div>
                )}
                {/* Swap profile binding - only relevant for the two swap events.
                    Dropdown options are filtered by the printer_models already
                    selected (a profile's "models" must intersect). Value "" = generic. */}
                {macroMeta?.swap_events?.includes(macroForm.event) && (
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('settings.macroSwapProfile')}
                    </label>
                    <Select
                      className="w-full"
                      value={macroForm.swap_profile ?? ''}
                      onChange={(e) => setMacroForm(prev => ({ ...prev, swap_profile: e.target.value || null }))}
                    >
                      <option value="">{t('settings.macroSwapProfileGeneric')}</option>
                      {(macroMeta?.swap_profiles ?? [])
                        .filter((p) =>
                          macroForm.printer_models.includes('*') ||
                          p.models.some((m) => macroForm.printer_models.includes(m))
                        )
                        .map((p) => (
                          <option key={p.id} value={p.id}>{p.label}</option>
                        ))}
                    </Select>
                    {macroForm.swap_profile && (
                      <p className="text-xs text-bambu-gray mt-1">
                        {macroMeta?.swap_profiles?.find((p) => p.id === macroForm.swap_profile)?.description}
                      </p>
                    )}
                  </div>
                )}
                <div className="flex items-center justify-between">
                  <label className="text-sm text-white">{t('settings.macroEnabled')}</label>
                  <Toggle
                    checked={macroForm.enabled}
                    onChange={(checked) => setMacroForm(prev => ({ ...prev, enabled: checked }))}
                  />
                </div>
              </div>
              {/* Right - G-code editor (only for action_type='gcode'; mqtt_action
                  macros have no gcode body, so we show a placeholder panel instead). */}
              <div className="lg:w-3/4 flex flex-col">
                {macroForm.action_type === 'mqtt_action' ? (
                  <div className="flex-1 flex items-center justify-center p-8 border border-dashed border-bambu-dark-tertiary rounded-lg text-sm text-bambu-gray text-center">
                    {t('settings.macroMqttActionDescription')}
                  </div>
                ) : (
                  <>
                    <label className="block text-sm text-bambu-gray mb-1">{t('settings.macroGcode')}</label>
                    <GcodeEditor
                      value={macroForm.gcode}
                      onChange={(val) => setMacroForm(prev => ({ ...prev, gcode: val }))}
                    />
                  </>
                )}
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-4">
              <Button
                variant="ghost"
                onClick={() => { setShowMacroModal(false); setEditingMacro(null); }}
              >
                {t('common.cancel')}
              </Button>
              <Button
                onClick={handleSaveMacro}
                disabled={createMacroMutation.isPending || updateMacroMutation.isPending}
              >
                {(createMacroMutation.isPending || updateMacroMutation.isPending) && (
                  <Loader2 className="w-4 h-4 animate-spin" />
                )}
                {t('common.save')}
              </Button>
            </div>
          </CardContent>
        </Modal>
      )}

      {/* Delete Macro Confirm */}
      {deleteMacroId !== null && (
        <ConfirmModal
          title={t('settings.macroDeleteConfirm')}
          message={t('settings.macroDeleteConfirm')}
          confirmText={t('common.delete')}
          variant="danger"
          onConfirm={() => deleteMacroMutation.mutate(deleteMacroId)}
          onCancel={() => setDeleteMacroId(null)}
        />
      )}

      {showChangePasswordModal && (
        <Modal
          onClose={() => {
            setShowChangePasswordModal(false);
            setChangePasswordData({ currentPassword: '', newPassword: '', confirmPassword: '' });
          }}
          title={t('settings.changePassword')}
          icon={<Key className="w-5 h-5 text-bambu-green" />}
          size="md"
        >
          <CardContent>
            <div className="space-y-4">
              <PasswordField
                label={t('changePassword.currentPassword')}
                value={changePasswordData.currentPassword}
                onChange={(currentPassword) => setChangePasswordData({ ...changePasswordData, currentPassword })}
                placeholder={t('settings.enterCurrentPassword')}
                autoComplete="current-password"
              />
              <PasswordField
                label={t('changePassword.newPassword')}
                value={changePasswordData.newPassword}
                onChange={(newPassword) => setChangePasswordData({ ...changePasswordData, newPassword })}
                placeholder={t('settings.enterNewPassword')}
                showRules
              />
              <PasswordField
                label={t('changePassword.confirmPassword')}
                value={changePasswordData.confirmPassword}
                onChange={(confirmPassword) => setChangePasswordData({ ...changePasswordData, confirmPassword })}
                placeholder={t('settings.confirmNewPassword')}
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
                    showToast(t('settings.toast.passwordsDoNotMatch'), 'error');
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
                    showToast(t('settings.toast.passwordChanged'), 'success');
                    setShowChangePasswordModal(false);
                    setChangePasswordData({ currentPassword: '', newPassword: '', confirmPassword: '' });
                  } catch (error: unknown) {
                    const message = error instanceof Error ? error.message : 'Failed to change password';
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
                    {t('settings.changing')}
                  </>
                ) : (
                  <>
                    <Key className="w-4 h-4" />
                    {t('settings.changePassword')}
                  </>
                )}
              </Button>
            </div>
          </CardContent>
        </Modal>
      )}
    </div>
  );
}
