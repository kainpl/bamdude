import { useQuery } from '@tanstack/react-query';
import { ChevronRight, Settings } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useLocation, useNavigate, useSearchParams } from 'react-router';
import { api, virtualPrinterApi } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import type { GitBackupStatus, CloudAuthStatus } from '../api/client';
import { WLEDSettings } from '../components/WLEDSettings';
import { Origins } from '../components/Origins';
import { canIssue } from '../utils/workshopRights';
import { LoadingBlock } from '../components/LoadingBlock';
import { VirtualPrinterList } from '../components/VirtualPrinterList';
import { GitBackupSettings } from '../components/GitBackupSettings';
import { FailureDetectionSettings } from '../components/FailureDetectionSettings';
import { useState, useEffect, useRef, useCallback, useMemo, type ReactNode } from 'react';
import { SettingsNav, type SettingsLocation, type SettingsTarget } from '../components/settings/tree/SettingsNav';
import { DEFAULT_SUB_PAGE, isSettingsPage, isSubPageOf, nodeByAnchor, providerCardAnchor, SETTINGS_TREE, type FilamentSubPage, type NotificationsSubPage, type SettingsAccess, type SettingsTreeNode, type UsersSubPage } from '../components/settings/tree/settingsTree';
import { GeneralPage } from './settings/GeneralPage';
import { SlicingPage } from './settings/SlicingPage';
import { PrintingPage } from './settings/PrintingPage';
import { MaintenanceSettingsPage } from './settings/MaintenanceSettingsPage';
import { NetworkPage } from './settings/NetworkPage';
import { PlugsPage } from './settings/PlugsPage';
import { NotificationsPage } from './settings/NotificationsPage';
import { CameraPage } from './settings/CameraPage';
import { ApiKeysPage } from './settings/ApiKeysPage';
import { FilamentMarkingPage } from './settings/FilamentMarkingPage';
import { FilamentPage } from './settings/FilamentPage';
import { UsersPage } from './settings/UsersPage';
import { useSettingsDraftController } from './settings/useSettingsDraftController';
import { useFromAfar } from '../utils/fromAfar';
import { SettingsDraftContext } from './settings/settingsDraftContext';

/**
 * The place an address names. It holds a page of the tree (the old tab) and,
 * on the pages that have them, a sub-page: `?tab=<page>&sub=<sub>`, with
 * `#<section id>` for a section, or `&provider=<id>` for the card of one
 * notification channel — so a link opens the same place.
 * Legacy: `?tab=email` is the Email sub-page of Authentication; an address
 * whose hash names a section opens that section's page, whatever tab it says
 * (the camera cards used to live under Printing and API Keys).
 */
function placeOf(address: { search: string; hash: string }): { location: SettingsLocation; target: Omit<SettingsTarget, 'nonce'> | null } {
  const params = new URLSearchParams(address.search);
  const tab = params.get('tab');
  const sub = params.get('sub');
  if (tab === 'email') return { location: { page: 'users', sub: 'email' }, target: null };
  const node = nodeByAnchor(address.hash.slice(1));
  if (node) {
    return { location: { page: node.page, sub: node.sub }, target: node.kind === 'section' ? { anchor: node.anchor } : null };
  }
  if (!isSettingsPage(tab)) return { location: { page: 'general' }, target: null };
  const location: SettingsLocation = { page: tab, sub: isSubPageOf(tab, sub) ? sub : undefined };
  const provider = Number(params.get('provider'));
  const onChannels = tab === 'notifications' && (location.sub ?? DEFAULT_SUB_PAGE[tab]) === DEFAULT_SUB_PAGE[tab];
  return { location, target: onChannels && provider > 0 ? { anchor: providerCardAnchor(provider), card: true } : null };
}

export function SettingsPage() {
  const navigate = useNavigate();
  const address = useLocation();
  const [searchParams] = useSearchParams();
  const { t } = useTranslation();
  const { user, authEnabled, isAdmin, hasPermission, loading: authLoading } = useAuth();
  // WLED (N02, upstream #3124): a printers:update tab.
  const canManageWled = !authLoading && hasPermission('printers:update');

  // Where the reader is; the address says it (see placeOf).
  const [opened] = useState(() => placeOf(address));
  const [location, setLocation] = useState<SettingsLocation>(opened.location);
  const [target, setTarget] = useState<SettingsTarget | null>(opened.target && { ...opened.target, nonce: 0 });
  const clearTarget = useCallback(() => setTarget(null), []);
  const activeTab = location.page;
  const usersSubTab: UsersSubPage = activeTab === 'users' && location.sub ? location.sub as UsersSubPage : 'users';
  const filamentSubTab: FilamentSubPage = activeTab === 'filament' && location.sub ? location.sub as FilamentSubPage : 'general';
  const notifSubTab: NotificationsSubPage = activeTab === 'notifications' && location.sub ? location.sub as NotificationsSubPage : 'providers';
  // N62: ``?tab=users&sub=printer-access&printer=<id>`` — a printer card's "Who has access" opens here.
  const accessPrinterParam = Number(searchParams.get('printer'));
  const accessPrinterId = searchParams.get('sub') === 'printer-access' && accessPrinterParam > 0 ? accessPrinterParam : null;

  // A link followed while Settings is open (a notice from the bell, Back) moves the page to it. The page's own
  // navigation has moved already and only writes the address down.
  const seenAddress = useRef(address.key);
  const ownAddress = useRef<string | null>(null);
  useEffect(() => {
    if (address.key === seenAddress.current) return;
    seenAddress.current = address.key;
    const own = ownAddress.current === address.search + address.hash;
    ownAddress.current = null;
    if (own) return;
    const place = placeOf(address);
    setLocation(place.location);
    if (place.target || place.location.page !== location.page || place.location.sub !== location.sub) {
      setTarget((previous) => ({ ...place.target, nonce: (previous?.nonce ?? 0) + 1 }));
    }
  }, [address, location]);

  /** Opens a place in the tree: its page, then its section or one of its texts. */
  const openSettings = (next: SettingsLocation, anchor?: string, text?: string) => {
    const sub = next.sub && next.sub !== DEFAULT_SUB_PAGE[next.page] ? next.sub : undefined;
    setLocation({ page: next.page, sub });
    setTarget((previous) => ({ anchor, text, nonce: (previous?.nonce ?? 0) + 1 }));
    const params = new URLSearchParams(searchParams);
    if (next.page === 'general') params.delete('tab');
    else params.set('tab', next.page);
    if (sub) params.set('sub', sub);
    else params.delete('sub');
    if (sub !== 'printer-access') params.delete('printer');
    params.delete('provider');
    const search = params.toString() && `?${params}`;
    const hash = anchor?.startsWith('card-') ? `#${anchor}` : '';
    ownAddress.current = search + hash;
    navigate({ search, hash }, { replace: true });
  };
  const openNode = (node: SettingsTreeNode, text?: string) =>
    openSettings({ page: node.page, sub: node.sub }, node.kind === 'section' ? node.anchor : undefined, text);
  const handleTabChange = (page: SettingsLocation['page']) => openSettings({ page });
  const openCameraCard = (cardId: string) => openSettings({ page: 'camera' }, cardId);

  // A WLED page the reader may not use (a deep link, or the right revoked meanwhile) goes back to General.
  useEffect(() => {
    if (!authLoading && activeTab === 'wled' && !canManageWled) handleTabChange('general');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authLoading, activeTab, canManageWled]);

  const settingsAccess = useMemo<SettingsAccess>(() => ({ isAdmin, hasPermission, signedIn: !!user }), [isAdmin, hasPermission, user]);
  const contentRef = useRef<HTMLDivElement>(null);
  const draft = useSettingsDraftController();
  const { isLoading, localSettings } = draft;

  const { data: smartPlugs } = useQuery({
    queryKey: ['smart-plugs'],
    queryFn: api.getSmartPlugs,
  });

  const { data: notificationProviders } = useQuery({
    queryKey: ['notification-providers'],
    queryFn: api.getNotificationProviders,
  });

  const { data: apiKeys } = useQuery({
    queryKey: ['api-keys'],
    queryFn: api.getAPIKeys,
  });

  // Virtual printer status for tab indicator
  const { data: virtualPrinterSettings } = useQuery({
    queryKey: ['virtual-printer-settings'],
    queryFn: virtualPrinterApi.getSettings,
    refetchInterval: 10000,
  });
  const virtualPrinterRunning = virtualPrinterSettings?.status?.running ?? false;

  // MQTT status for Network tab
  const { data: mqttStatus } = useQuery({
    queryKey: ['mqtt-status'],
    queryFn: api.getMQTTStatus,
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

  const countBadge = (count: number | undefined) =>
    count ? <span className="text-xs bg-bambu-dark-tertiary px-1.5 py-0.5 rounded-full">{count}</span> : null;
  const statusDot = (on: boolean) => <span className={`w-2 h-2 rounded-full ${on ? 'bg-green-400' : 'bg-gray-500'}`} />;
  const navBadges: Partial<Record<string, ReactNode>> = {
    notifications: countBadge(notificationProviders?.length),
    plugs: countBadge(smartPlugs?.length),
    network: statusDot(!!mqttStatus?.enabled),
    'virtual-printer': statusDot(!!virtualPrinterRunning),
    apikeys: countBadge(apiKeys?.length),
    'failure-detection': statusDot(!!obicoActive),
    users: authEnabled ? statusDot(true) : null,
    'users/email': advancedAuthStatus?.advanced_auth_enabled ? statusDot(true) : null,
    'users/ldap': isAdmin && hasPermission('users:create') && ldapStatus?.ldap_enabled ? statusDot(true) : null,
    backup: statusDot(!!(cloudAuthStatus?.is_authenticated && gitBackupStatus?.configured && gitBackupStatus?.enabled)),
  };

  // The page, its sub-page — what the content below is.
  const breadcrumb = (() => {
    const page = SETTINGS_TREE.find((node) => node.page === location.page);
    const sub = location.sub ? page?.children?.find((node) => node.kind === 'page' && node.sub === location.sub) : undefined;
    return [page, sub].filter((node): node is SettingsTreeNode => !!node);
  })();

  // ⚠️ Title, the tree and its search are drawn before the settings arrive.
  // The gate below used to replace the whole page with a spinner, so the
  // navigation — local state that needs nothing from the server — went with
  // it, and a slow settings query looked like a page that had failed to open.
  const fromAfar = useFromAfar();
  const renderShell = (content: ReactNode) => (
    <div className="p-4">
      <div className="mb-4">
        <h1 className="text-2xl font-bold text-white flex items-center gap-3"><Settings className="w-6 h-6 text-bambu-green" />{t('settings.title')}</h1>
        <p className="text-sm text-bambu-gray">{t('settings.configureBamdude')}</p>
        {/* From afar nobody is an administrator, and the cards that ask for one say only that. */}
        {fromAfar && <p className="mt-1 text-sm text-yellow-700 dark:text-yellow-400">{t('remote.settings')}</p>}
      </div>
      <div className="flex flex-col lg:flex-row lg:items-start gap-4 lg:gap-6">
        {/* The tree keeps its width. Up to Full HD the cards stand in one column of
            at most 64rem; on a wider monitor (2K, 4K) the column takes the rest of
            the room rather than leaving it empty. */}
        <aside className="lg:w-72 lg:shrink-0 lg:sticky lg:top-[calc(var(--app-top)+1rem)] lg:max-h-[calc(100dvh-var(--app-top)-2rem)] flex flex-col min-h-0">
          <SettingsNav
            access={settingsAccess}
            location={location}
            onNavigate={openNode}
            contentRef={contentRef}
            target={target}
            onTargetReached={clearTarget}
            badges={navBadges}
          />
        </aside>
        <div ref={contentRef} className="min-w-0 flex-1 max-w-5xl 3xl:max-w-none space-y-4">
          <nav aria-label={t('settings.tree.breadcrumb')} className="hidden lg:flex items-center gap-1.5 text-sm text-bambu-gray">
            {breadcrumb.map((node, index) => (
              <span key={node.key} className="flex items-center gap-1.5">
                {index > 0 && <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />}
                {index < breadcrumb.length - 1 ? (
                  <button type="button" className="hover:text-white" onClick={() => openNode(node)}>
                    {t(node.labelKey, { defaultValue: node.labelFallback ?? node.labelKey })}
                  </button>
                ) : (
                  <span className="text-gray-900 dark:text-white font-medium">{t(node.labelKey, { defaultValue: node.labelFallback ?? node.labelKey })}</span>
                )}
              </span>
            ))}
          </nav>
          {content}
        </div>
      </div>
    </div>
  );

  if (isLoading || !localSettings) {
    return renderShell(<LoadingBlock label={t('common.loading')} />);
  }

  return renderShell(
    <SettingsDraftContext.Provider value={{ ...draft, localSettings }}>
      {activeTab === 'general' && <GeneralPage onOpenPage={handleTabChange} />}
      {activeTab === 'nova-poshta' && user && hasPermission('orders:read') && canIssue(hasPermission) && <div id="page-nova-poshta"><Origins key={user.id} userId={user.id} /></div>}
      {activeTab === 'slicing' && <SlicingPage />}
      {activeTab === 'printing' && <PrintingPage />}
      {activeTab === 'maintenance' && <MaintenanceSettingsPage />}
      {activeTab === 'wled' && canManageWled && <div id="page-wled" className="space-y-4"><WLEDSettings /></div>}
      {activeTab === 'network' && <NetworkPage />}
      {activeTab === 'plugs' && <PlugsPage />}
      {activeTab === 'notifications' && <NotificationsPage sub={notifSubTab} />}
      {activeTab === 'camera' && <CameraPage />}
      {activeTab === 'apikeys' && <ApiKeysPage onOpenCard={openCameraCard} />}
      {activeTab === 'virtual-printer' && (
        <div id="page-virtual-printer" className="space-y-4">
          <VirtualPrinterList />
        </div>
      )}
      {activeTab === 'filament' && filamentSubTab === 'marking' && <FilamentMarkingPage />}
      {activeTab === 'filament' && filamentSubTab === 'general' && <FilamentPage />}
      {activeTab === 'failure-detection' && (
        <div id="page-failure-detection" className="space-y-4">
          <FailureDetectionSettings />
        </div>
      )}
      {activeTab === 'users' && <UsersPage sub={usersSubTab} accessPrinterId={accessPrinterId} />}
      {activeTab === 'backup' && isAdmin && (
        <div id="page-backup" className="space-y-4"><GitBackupSettings /></div>
      )}
    </SettingsDraftContext.Provider>,
  );
}
