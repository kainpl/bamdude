import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { NumberInput } from '../../components/NumberInput';
import { Loader2, AlertTriangle, RotateCcw, Download, RefreshCw, ExternalLink, Globe, FileText, Trash2, Database, Palette } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import type { UpdateStatus, StorageUsageResponse } from '../../api/client';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { LicencesModal } from '../../components/LicencesModal';
import { CopyButton } from '../../components/CopyButton';
import { Button } from '../../components/Button';
import { Select } from '../../components/Select';
import { Modal } from '../../components/Modal';
import { DocumentSupplierCard } from '../../components/settings/DocumentSupplierCard';
import { ConfirmModal } from '../../components/ConfirmModal';
import { ArchiveCleanupSettingsBlock } from '../../components/ArchiveCleanupSettingsBlock';
import { LastNextRunCards } from '../../components/LastNextRunCards';
import { ExternalLinksSettings } from '../../components/ExternalLinksSettings';
import { Toggle } from '../../components/Toggle';
import { defaultNavItems, getDefaultView, setDefaultView } from '../../components/Layout';
import { availableLanguages, getInterfaceLanguage } from '../../i18n/languages';
import { useToast } from '../../contexts/ToastContext';
import { useTheme, type ThemeStyle, type DarkBackground, type LightBackground, type ThemeAccent } from '../../contexts/ThemeContext';
import { useState, useEffect, useId } from 'react';
import { type SettingsLocation } from '../../components/settings/tree/SettingsNav';
import { RetentionCard } from '../../components/settings/RetentionCard';
import { InterfaceDensityControls } from '../../components/settings/InterfaceDensityControls';
import { StepPreviewUpdateNote } from '../../components/StepPreviewUpdateNote';
import { useSettingsDraft } from './settingsDraftContext';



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

export function GeneralPage({ onOpenPage }: { onOpenPage: (page: SettingsLocation['page']) => void }) {
  const queryClient = useQueryClient();
  const { t, i18n } = useTranslation();
  const { showToast } = useToast();
  const { authEnabled, hasPermission } = useAuth();
  const { settings, localSettings, setLocalSettings, updateSetting, updateMutation } = useSettingsDraft();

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
  const [defaultView, setDefaultViewState] = useState<string>(getDefaultView());

  // Confirm modal states
  const [showClearLogsConfirm, setShowClearLogsConfirm] = useState(false);
  const [showClearStorageConfirm, setShowClearStorageConfirm] = useState(false);
  const [showReleaseNotes, setShowReleaseNotes] = useState(false);
  const [showLicences, setShowLicences] = useState(false);
  const [storageUsageRefreshing, setStorageUsageRefreshing] = useState(false);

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
      const message = error instanceof Error ? error.message : t('settings.toast.storageRefreshFailed');
      showToast(message, 'error');
    } finally {
      setStorageUsageRefreshing(false);
    }
  };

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

  return (
    <>
      <div id="page-general" className="space-y-4">
        <Card id="card-general">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white">{t('settings.tree.languageAndFormats')}</h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">
                  <Globe className="w-4 h-4 inline mr-1" />
                  {t('settings.language')}
                </label>
                <Select
                  className="w-full"
                  value={settings?.language ?? i18n.language}
                  onChange={(e) => {
                    const newLang = e.target.value;
                    // Block server persist if the user lacks settings:update —
                    // without this guard the fire-and-forget api.updateSettings
                    // call below would 403 silently while a success toast flashed.
                    if (!hasPermission('settings:update')) {
                      showToast(t('settings.toast.noPermissionUpdate'), 'error');
                      return;
                    }
                    // The interface follows the system language only in a browser
                    // whose person chose no language of their own.
                    if (!getInterfaceLanguage()) i18n.changeLanguage(newLang);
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

          <Card id="card-appearance">
            <CardHeader>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Palette className="w-5 h-5" />
                {t('settings.appearance')}
              </h2>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="space-y-1.5">
                <label htmlFor="order-progress-view" className="block text-sm font-medium text-white">
                  {t('settings.orderProgress.label')}
                </label>
                <Select
                  id="order-progress-view"
                  aria-describedby="order-progress-help"
                  className="w-full sm:max-w-md"
                  value={localSettings.order_progress_view ?? 'classic'}
                  onChange={(e) => updateSetting('order_progress_view', e.target.value as typeof localSettings.order_progress_view)}
                >
                  <option value="classic">{t('settings.orderProgress.classic')}</option>
                  <option value="stacked">{t('settings.orderProgress.stacked')}</option>
                  <option value="separate">{t('settings.orderProgress.separate')}</option>
                  <option value="both">{t('settings.orderProgress.both')}</option>
                </Select>
                <p id="order-progress-help" className="text-xs text-bambu-gray">
                  {t('settings.orderProgress.help')}
                </p>
              </div>
              <div className="space-y-1.5">
                <label htmlFor="queue-printer-view" className="block text-sm font-medium text-white">
                  {t('settings.queuePrinterView.label')}
                </label>
                <Select
                  id="queue-printer-view"
                  aria-describedby="queue-printer-help"
                  className="w-full sm:max-w-md"
                  value={localSettings.queue_printer_view ?? 'classic'}
                  onChange={(e) => updateSetting('queue_printer_view', e.target.value as typeof localSettings.queue_printer_view)}
                >
                  <option value="classic">{t('settings.queuePrinterView.classic')}</option>
                  <option value="conveyor">{t('settings.queuePrinterView.conveyor')}</option>
                </Select>
                <p id="queue-printer-help" className="text-xs text-bambu-gray">
                  {t('settings.queuePrinterView.help')}
                </p>
              </div>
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

              <InterfaceDensityControls />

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
          <div id="card-external-links"><ExternalLinksSettings /></div>

          {/* Sidebar Order */}
          <Card id="card-sidebar">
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
                      />
                    </div>
                  )}
                </div>
              </div>
            </CardContent>
          </Card>


          {/* Archive Settings */}
          <Card id="card-archive">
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
          <Card id="card-file-manager">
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

          <Card id="card-updates">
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
                          {t('nav.updateAvailable', { version: updateCheck.latest_version })}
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
                            aria-label={t('settings.viewReleaseOnGitHub')} data-hint={t('settings.viewReleaseOnGitHub')}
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
                        disabled={applyUpdateMutation.isPending || !hasPermission('updates:apply')}
                        data-hint={hasPermission('updates:apply') ? undefined : t('settings.noUpdateApplyPermission')}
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
          <Card id="card-data-management">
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
                      'Log a warning for any database statement slower than this. 0 turns it off. The log records the statement text only – never the values bound to it.',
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
                              data-hint={`${category.label}: ${category.formatted}`}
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
                  onClick={() => onOpenPage('backup')}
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
      {showLicences && <LicencesModal onClose={() => setShowLicences(false)} />}
      {showReleaseNotes && updateCheck?.release_notes && (
        <Modal
          onClose={() => setShowReleaseNotes(false)}
          labelledBy={releaseNotesHeadingId}
          header={
            <div className="min-w-0">
              <h2 id={releaseNotesHeadingId} className="text-lg font-semibold text-white">
                {t('settings.releaseNotes')} – v{updateCheck.latest_version}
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
                  {t('nav.viewOnGitHubIcon')}
                </Button>
              </a>
            )}
            <Button
              onClick={() => setShowReleaseNotes(false)}
              className="flex-1"
            >
              {t('common.close')}
            </Button>
          </div>
        </Modal>
      )}
    </>
  );
}
