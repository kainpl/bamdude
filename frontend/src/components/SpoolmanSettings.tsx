import { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Loader2, Check, X, RefreshCw, Link2, Database, Info, AlertTriangle, Package, ExternalLink, Tags } from 'lucide-react';
import { api, ApiError } from '../api/client';
import type { SkippedSpool, SpoolmanSyncResult, SpoolmanTagMigrationReport, Printer } from '../api/client';
import { invalidateSpoolViews } from '../utils/queryInvalidation';
import { spoolmanSourceRefusalText } from '../utils/spoolmanSourceRefusal';
import { Card, CardContent, CardHeader } from './Card';
import { Button } from './Button';
import { ConfirmModal } from './ConfirmModal';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';
import { Select } from './Select';
import { SpoolmanSizeMismatches } from './SpoolmanSizeMismatches';

const SKIP_REASON_KEYS: Record<SkippedSpool['code'], string> = {
  no_tag: 'settings.spoolmanSyncResult.skipNoTag',
  auto_add_off: 'settings.spoolmanSyncResult.skipAutoAddOff',
};

export function SpoolmanSettings() {
  const { isAdmin, hasPermission } = useAuth();
  const canConfigure = isAdmin && hasPermission('settings:update');
  // Copying tags writes to Spoolman spools: the route asks the inventory right.
  const canCopyTags = hasPermission('inventory:update');
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const [localEnabled, setLocalEnabled] = useState(false);
  const [localUrl, setLocalUrl] = useState('');
  const [localSyncMode, setLocalSyncMode] = useState('auto');
  const [localDisableWeightSync, setLocalDisableWeightSync] = useState(false);
  const [localReportPartialUsage, setLocalReportPartialUsage] = useState(true);
  const [localAutoAddUnknownRfid, setLocalAutoAddUnknownRfid] = useState(true);
  const [selectedPrinterId, setSelectedPrinterId] = useState<number | 'all'>('all');
  const [isInitialized, setIsInitialized] = useState(false);
  const [showAllSkipped, setShowAllSkipped] = useState(false);
  const [showAmsSyncConfirm, setShowAmsSyncConfirm] = useState(false);
  const [showSpoolmanAmsSyncConfirm, setShowSpoolmanAmsSyncConfirm] = useState(false);
  // The mode the operator clicked, waiting for the confirmation. Switching clears
  // every slot assignment of the mode being left, so it is never auto-saved
  // (audit D4, upstream #2812: a look at the page, four clicks, and a farm's
  // assignments were gone).
  const [pendingMode, setPendingMode] = useState<boolean | null>(null);
  // What saving the address would take away, waiting for the confirmation. A new
  // address is another Spoolman database to BamDude, and the save removes every slot
  // assignment and K link (spec spoolman-binding-identity §9), so the address is
  // never auto-saved either.
  const [addressPreview, setAddressPreview] = useState<
    Awaited<ReturnType<typeof api.getSpoolmanAddressChangePreview>> | null
  >(null);
  // The address as last saved: a refetch after another field's save keeps an edit in progress.
  const savedUrlRef = useRef<string | null>(null);

  // Fetch Spoolman settings
  const { data: settings, isLoading: settingsLoading } = useQuery({
    queryKey: ['spoolman-settings'],
    queryFn: api.getSpoolmanSettings,
  });

  // Fetch Spoolman status
  const { data: status, isLoading: statusLoading, refetch: refetchStatus } = useQuery({
    queryKey: ['spoolman-status'],
    queryFn: api.getSpoolmanStatus,
    refetchInterval: 30000, // Refresh every 30 seconds
  });

  // Fetch printers for the dropdown
  const { data: printers } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  // Initialize local state from settings
  useEffect(() => {
    if (settings) {
      setLocalEnabled(settings.spoolman_enabled === 'true');
      const savedUrl = settings.spoolman_url || '';
      // The previous saved address is read NOW: the updater runs at the next render,
      // after the ref below already holds the new one, and would then keep '' for good.
      const previousSavedUrl = savedUrlRef.current;
      setLocalUrl((current) =>
        previousSavedUrl === null || current === previousSavedUrl ? savedUrl : current,
      );
      savedUrlRef.current = savedUrl;
      setLocalSyncMode(settings.spoolman_sync_mode || 'auto');
      setLocalDisableWeightSync(settings.spoolman_disable_weight_sync === 'true');
      setLocalReportPartialUsage(settings.spoolman_report_partial_usage !== 'false');
      setLocalAutoAddUnknownRfid(settings.auto_add_unknown_rfid !== 'false');
      setIsInitialized(true);
    }
  }, [settings]);

  // Auto-save when settings change (after initial load)
  // Intentionally omit saveMutation and settings from deps to avoid infinite loops
  useEffect(() => {
    if (!canConfigure || !isInitialized || !settings) return;

    // ⚠️ Neither the mode nor the address is here: each is saved only through its
    // confirmation below — not even along with another field.
    const hasChanges =
      (settings.spoolman_sync_mode || 'auto') !== localSyncMode ||
      (settings.spoolman_disable_weight_sync === 'true') !== localDisableWeightSync ||
      (settings.spoolman_report_partial_usage !== 'false') !== localReportPartialUsage ||
      (settings.auto_add_unknown_rfid !== 'false') !== localAutoAddUnknownRfid;

    if (hasChanges) {
      const timeoutId = setTimeout(() => {
        saveMutation.mutate();
      }, 500);
      return () => clearTimeout(timeoutId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [localSyncMode, localDisableWeightSync, localReportPartialUsage, localAutoAddUnknownRfid, isInitialized, canConfigure]);

  // Save mutation
  const saveMutation = useMutation({
    mutationFn: () =>
      api.updateSpoolmanSettings({
        spoolman_sync_mode: localSyncMode,
        spoolman_disable_weight_sync: localDisableWeightSync ? 'true' : 'false',
        spoolman_report_partial_usage: localReportPartialUsage ? 'true' : 'false',
        auto_add_unknown_rfid: localAutoAddUnknownRfid ? 'true' : 'false',
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['spoolman-settings'] });
      queryClient.invalidateQueries({ queryKey: ['spoolman-status'] });
      queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      queryClient.invalidateQueries({ queryKey: ['spoolman-inventory-filaments'] });
      showToast(t('settings.toast.settingsSaved'));
    },
    onError: (error: Error) => {
      // A print accounting in Spoolman holds its address and database (C047 S38).
      const refused = spoolmanSourceRefusalText(error, t);
      showToast(refused ?? t('settings.toast.saveFailed'), refused ? 'warning' : 'error');
    },
  });

  // What the pending switch takes away — asked when the confirmation opens.
  const { data: switchPreview, isLoading: switchPreviewLoading } = useQuery({
    queryKey: ['spoolman-mode-switch-preview', pendingMode],
    queryFn: () => api.getSpoolmanModeSwitchPreview(pendingMode === true),
    enabled: pendingMode !== null,
    staleTime: 0,
  });

  const modeSwitchMutation = useMutation({
    mutationFn: (enable: boolean) => api.updateSpoolmanSettings({ spoolman_enabled: enable ? 'true' : 'false' }),
    onSuccess: (_data, enable) => {
      setLocalEnabled(enable);
      setPendingMode(null);
      queryClient.invalidateQueries({ queryKey: ['spoolman-settings'] });
      queryClient.invalidateQueries({ queryKey: ['spoolman-status'] });
      queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      queryClient.invalidateQueries({ queryKey: ['spoolman-inventory-filaments'] });
      showToast(t('settings.toast.settingsSaved'));
    },
    onError: (error: Error) => {
      const refused = spoolmanSourceRefusalText(error, t);
      showToast(refused ?? t('settings.toast.saveFailed'), refused ? 'warning' : 'error');
    },
  });

  const requestMode = (enable: boolean) => {
    if (enable === localEnabled) return;
    setPendingMode(enable);
  };

  const urlEdited = isInitialized && localUrl.trim() !== (settings?.spoolman_url || '').trim();

  const addressMutation = useMutation({
    mutationFn: () => api.updateSpoolmanSettings({ spoolman_url: localUrl }),
    onSuccess: () => {
      setAddressPreview(null);
      queryClient.invalidateQueries({ queryKey: ['spoolman-settings'] });
      queryClient.invalidateQueries({ queryKey: ['spoolman-status'] });
      queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      queryClient.invalidateQueries({ queryKey: ['spoolman-inventory-filaments'] });
      invalidateSpoolViews(queryClient);
      showToast(t('settings.toast.settingsSaved'));
    },
    onError: (error: Error) => {
      // A print accounting in Spoolman holds its address and database (C047 S38).
      const refused = spoolmanSourceRefusalText(error, t);
      showToast(refused ?? t('settings.toast.saveFailed'), refused ? 'warning' : 'error');
    },
  });

  // Asked first: a change of database is confirmed, anything else is saved at once.
  const addressPreviewMutation = useMutation({
    mutationFn: () => api.getSpoolmanAddressChangePreview(localUrl),
    onSuccess: (preview) => {
      if (preview.base_change) setAddressPreview(preview);
      else addressMutation.mutate();
    },
    onError: () => showToast(t('settings.toast.saveFailed'), 'error'),
  });

  // Connect mutation
  const connectMutation = useMutation({
    mutationFn: api.connectSpoolman,
    onSuccess: () => {
      refetchStatus();
    },
    onError: () => {
      showToast(t('settings.toast.saveFailed'), 'error');
    },
  });

  // Sync all mutation
  const syncAllMutation = useMutation({
    mutationFn: api.syncAllPrintersAms,
    onSuccess: (data: SpoolmanSyncResult) => {
      showToast(t('settings.spoolmanAmsSyncSuccess', { synced: data.synced_count, skipped: 0 }), 'success');
    },
    onError: () => {
      showToast(t('settings.toast.saveFailed'), 'error');
    },
  });

  // Sync single printer mutation
  const syncPrinterMutation = useMutation({
    mutationFn: (printerId: number) => api.syncPrinterAms(printerId),
    onSuccess: (data: SpoolmanSyncResult) => {
      showToast(t('settings.spoolmanAmsSyncSuccess', { synced: data.synced_count, skipped: 0 }), 'success');
    },
    onError: () => {
      showToast(t('settings.toast.saveFailed'), 'error');
    },
  });

  // Helper to handle sync based on selection
  const handleSync = () => {
    if (selectedPrinterId === 'all') {
      syncAllMutation.mutate();
    } else {
      syncPrinterMutation.mutate(selectedPrinterId);
    }
  };

  // Inventory AMS weight sync mutation
  const amsSyncMutation = useMutation({
    mutationFn: api.syncWeightsFromAms,
    onSuccess: (data) => {
      invalidateSpoolViews(queryClient);
      queryClient.invalidateQueries({ queryKey: ['inventory-spools'] });
      showToast(t('settings.amsSyncSuccess', { synced: data.synced, skipped: data.skipped }), 'success');
      if (data.skipped_printers) {
        showToast(t('settings.amsSyncSkippedPrinting', { count: data.skipped_printers }), 'warning');
      }
      setShowAmsSyncConfirm(false);
    },
    onError: () => {
      showToast(t('settings.amsSyncError'), 'error');
      setShowAmsSyncConfirm(false);
    },
  });

  // Spoolman AMS weight sync mutation
  const spoolmanAmsSyncMutation = useMutation({
    mutationFn: api.syncSpoolmanAmsWeights,
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: ['spoolman-inventory-spools'] });
      showToast(t('settings.spoolmanAmsSyncSuccess', { synced: data.synced, skipped: data.skipped }), 'success');
      if (data.skipped_printers) {
        showToast(t('settings.amsSyncSkippedPrinting', { count: data.skipped_printers }), 'warning');
      }
      setShowSpoolmanAmsSyncConfirm(false);
    },
    onError: (error: Error) => {
      if (error instanceof ApiError && error.status === 503) {
        showToast(t('settings.spoolmanAmsSyncErrorUnreachable'), 'error');
      } else if (error instanceof ApiError && error.status === 400) {
        showToast(t('settings.spoolmanAmsSyncErrorNotConfigured'), 'error');
      } else {
        showToast(t('settings.spoolmanAmsSyncError'), 'error');
      }
      setShowSpoolmanAmsSyncConfirm(false);
    },
  });

  // Native tags: a preview first, the copy only from its report. The server
  // decides what is a conflict; nothing here settles one.
  const [tagReport, setTagReport] = useState<SpoolmanTagMigrationReport | null>(null);
  const tagMigrationMutation = useMutation({
    mutationFn: (dryRun: boolean) => api.migrateSpoolmanTags(dryRun),
    onSuccess: (report) => {
      setTagReport(report);
      if (!report.dry_run) {
        queryClient.invalidateQueries({ queryKey: ['spoolman-inventory-spools'] });
        showToast(t('settings.nativeTagsMoved', { count: report.moved.length }), 'success');
      }
    },
    onError: (error: Error) => {
      // The refusal's own sentence: a Spoolman that turned out to have no
      // native tags by its code, anything else as the server worded it.
      if (error instanceof ApiError && error.code === 'spoolman_without_native_tags') {
        showToast(t('settings.nativeTagsUnavailable'), 'error');
      } else {
        showToast(error.message || t('settings.nativeTagsError'), 'error');
      }
    },
  });
  const tagFailureText = (failure: NonNullable<SpoolmanTagMigrationReport['failed']>[number]) => {
    const values = { spool: failure.spool_id, tag: failure.tag };
    if (failure.reason === 'spool_gone') return t('settings.nativeTagsFailedGone', values);
    if (failure.reason === 'unreachable') return t('settings.nativeTagsFailedUnreachable', values);
    if (failure.reason === 'being_deleted') return t('settings.nativeTagsFailedBeingDeleted', values);
    return t('settings.nativeTagsFailedRefused', values);
  };
  const tagConflictText = (conflict: SpoolmanTagMigrationReport['conflicts'][number]) => {
    const values = { spool: conflict.spool_id, tag: conflict.tag, holder: conflict.holder };
    if (conflict.reason === 'shared_extra_tag') return t('settings.nativeTagsConflictShared', values);
    if (conflict.reason === 'held_by_filament') return t('settings.nativeTagsConflictFilament', values);
    if (conflict.reason === 'held_by_spool' && conflict.holder !== null) {
      return conflict.holder_archived
        ? t('settings.nativeTagsConflictArchived', values)
        : t('settings.nativeTagsConflictSpool', values);
    }
    return t('settings.nativeTagsConflictElsewhere', values);
  };

  // Combine mutation states
  const isSyncing = syncAllMutation.isPending || syncPrinterMutation.isPending;
  const syncResult = selectedPrinterId === 'all' ? syncAllMutation.data : syncPrinterMutation.data;
  const syncSuccess = selectedPrinterId === 'all' ? syncAllMutation.isSuccess : syncPrinterMutation.isSuccess;

  if (settingsLoading) {
    return (
      <Card>
        <CardHeader>
          <div className="flex items-center gap-2">
            <Database className="w-5 h-5 text-bambu-green" />
            <h2 className="text-lg font-semibold text-white">{t('settings.filamentTracking')}</h2>
          </div>
        </CardHeader>
        <CardContent>
          <div className="flex justify-center py-8">
            <Loader2 className="w-6 h-6 text-bambu-green animate-spin" />
          </div>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Database className="w-5 h-5 text-bambu-green" />
            <h2 className="text-lg font-semibold text-white">{t('settings.filamentTracking')}</h2>
          </div>
          {saveMutation.isPending && (
            <Loader2 className="w-4 h-4 text-bambu-green animate-spin" />
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <p className="text-sm text-bambu-gray">
          {t('settings.filamentTrackingDesc')}
        </p>

        {/* Mode selector cards */}
        <div className="grid grid-cols-2 gap-3">
          {/* Built-in Inventory */}
          <button
            type="button"
            disabled={!canConfigure} onClick={() => requestMode(false)}
            className={`p-3 rounded-lg border-2 text-left transition-colors ${
              !localEnabled
                ? 'border-bambu-green bg-bambu-green/10'
                : 'border-bambu-dark-tertiary bg-bambu-dark hover:border-bambu-gray/50'
            }`}
          >
            <div className="flex items-center gap-2 mb-1.5">
              <Package className={`w-4 h-4 ${!localEnabled ? 'text-bambu-green' : 'text-bambu-gray'}`} />
              <span className={`text-sm font-medium ${!localEnabled ? 'text-white' : 'text-bambu-gray'}`}>
                {t('settings.trackingModeBuiltIn')}
              </span>
            </div>
            <p className={`text-xs ${!localEnabled ? 'text-bambu-gray' : 'text-bambu-gray/60'}`}>
              {t('settings.trackingModeBuiltInDesc')}
            </p>
            {!localEnabled && (
              <div className="flex items-center gap-1 mt-2">
                <Check className="w-3 h-3 text-bambu-green" />
                <span className="text-xs text-bambu-green">{t('common.enabled')}</span>
              </div>
            )}
          </button>

          {/* Spoolman */}
          <button
            type="button"
            disabled={!canConfigure} onClick={() => requestMode(true)}
            className={`p-3 rounded-lg border-2 text-left transition-colors ${
              localEnabled
                ? 'border-bambu-green bg-bambu-green/10'
                : 'border-bambu-dark-tertiary bg-bambu-dark hover:border-bambu-gray/50'
            }`}
          >
            <div className="flex items-center gap-2 mb-1.5">
              <ExternalLink className={`w-4 h-4 ${localEnabled ? 'text-bambu-green' : 'text-bambu-gray'}`} />
              <span className={`text-sm font-medium ${localEnabled ? 'text-white' : 'text-bambu-gray'}`}>
                Spoolman
              </span>
            </div>
            <p className={`text-xs ${localEnabled ? 'text-bambu-gray' : 'text-bambu-gray/60'}`}>
              {t('settings.trackingModeSpoolmanDesc')}
            </p>
            {localEnabled && (
              <div className="flex items-center gap-1 mt-2">
                <Check className="w-3 h-3 text-bambu-green" />
                <span className="text-xs text-bambu-green">{t('common.enabled')}</span>
              </div>
            )}
          </button>
        </div>

        {/* Auto-add unknown RFID toggle — applies to both internal and Spoolman modes */}
        <div className="flex items-center justify-between pt-2 border-t border-bambu-dark-tertiary">
          <div className="pr-4">
            <p className="text-white">{t('settings.autoAddUnknownRfid')}</p>
            <p className="text-sm text-bambu-gray">
              {t('settings.autoAddUnknownRfidDesc')}
            </p>
          </div>
          <label className="relative inline-flex items-center cursor-pointer">
            <input
              type="checkbox"
              checked={localAutoAddUnknownRfid}
              disabled={!canConfigure}
              onChange={(e) => setLocalAutoAddUnknownRfid(e.target.checked)}
              className="sr-only peer"
            />
            <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
          </label>
        </div>

        {/* Built-in Inventory details */}
        {!localEnabled && (
          <div className="space-y-3">
            <div className="p-3 bg-bambu-green/5 border border-bambu-green/20 rounded-lg">
              <div className="flex gap-2">
                <Info className="w-4 h-4 text-bambu-green flex-shrink-0 mt-0.5" />
                <div className="text-xs text-bambu-gray">
                  <ul className="list-disc list-inside space-y-0.5">
                    <li>{t('settings.builtInFeatureRfid')}</li>
                    <li>{t('settings.builtInFeatureUsage')}</li>
                    <li>{t('settings.builtInFeatureCatalog')}</li>
                    <li>{t('settings.builtInFeatureThirdParty')}</li>
                  </ul>
                </div>
              </div>
            </div>

            <Button
              variant="secondary"
              size="sm"
              onClick={() => setShowAmsSyncConfirm(true)}
              disabled={amsSyncMutation.isPending}
            >
              {amsSyncMutation.isPending ? (
                <Loader2 className="w-4 h-4 mr-2 animate-spin" />
              ) : (
                <RefreshCw className="w-4 h-4 mr-2" />
              )}
              {t('settings.amsSyncButton')}
            </Button>
          </div>
        )}

        {/* Spoolman settings - only shown when Spoolman mode is selected */}
        {localEnabled && (
          <div className="space-y-4">
            {/* Info banner about sync requirements */}
            <div className="p-3 bg-blue-50 dark:bg-blue-500/10 border border-blue-300 dark:border-blue-500/30 rounded-lg">
              <div className="flex gap-2">
                <Info className="w-4 h-4 text-blue-600 dark:text-blue-400 flex-shrink-0 mt-0.5" />
                <div className="text-xs text-blue-700 dark:text-blue-300">
                  <p className="font-medium mb-1">{t('settings.howSyncWorks')}</p>
                  <ul className="list-disc list-inside space-y-0.5 text-blue-700/90 dark:text-blue-300/80">
                    <li>{t('settings.syncInfoRfidOnly')}</li>
                    <li>{t('settings.syncInfoAutoCreate')}</li>
                    <li>{t('settings.syncInfoThirdPartySkipped')}</li>
                  </ul>
                  <p className="font-medium mt-2 mb-1">{t('settings.linkingExistingSpools')}</p>
                  <p className="text-blue-700/90 dark:text-blue-300/80">
                    {t('settings.linkingExistingSpoolsDesc')}
                  </p>
                </div>
              </div>
            </div>

            {/* URL input */}
            <div>
              <label className="block text-sm text-bambu-gray mb-1">
                {t('settings.spoolmanUrl')}
              </label>
              <div className="flex gap-2">
                <input
                  type="text"
                  placeholder="http://192.168.1.100:7912"
                  value={localUrl}
                  disabled={!canConfigure} onChange={(e) => setLocalUrl(e.target.value)}
                  className="min-w-0 flex-1 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray/50 focus:border-bambu-green focus:outline-none"
                />
                {canConfigure && (
                  <Button
                    onClick={() => addressPreviewMutation.mutate()}
                    disabled={!urlEdited || addressPreviewMutation.isPending || addressMutation.isPending}
                  >
                    {addressPreviewMutation.isPending || addressMutation.isPending ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <Check className="w-4 h-4" />
                    )}
                    {t('settings.spoolmanAddress.save')}
                  </Button>
                )}
              </div>
              <p className="text-xs text-bambu-gray mt-1">
                {urlEdited ? t('settings.spoolmanAddress.unsaved') : t('settings.spoolmanUrlHint')}
              </p>
            </div>

            {/* Sync mode */}
            <div>
              <label className="block text-sm text-bambu-gray mb-1">
                {t('settings.syncMode')}
              </label>
              <Select
                className="w-full"
                value={localSyncMode}
                disabled={!canConfigure} onChange={(e) => setLocalSyncMode(e.target.value)}
              >
                <option value="auto">{t('settings.syncModeAuto')}</option>
                <option value="manual">{t('settings.syncModeManual')}</option>
              </Select>
              <p className="text-xs text-bambu-gray mt-1">
                {localSyncMode === 'auto'
                  ? t('settings.syncModeAutoDesc')
                  : t('settings.syncModeManualDesc')}
              </p>
            </div>

            {/* Disable Weight Sync toggle - only show when sync mode is auto */}
            {localSyncMode === 'auto' && (
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('spoolman.disableWeightSync')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('spoolman.disableWeightSyncDesc')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localDisableWeightSync}
                    disabled={!canConfigure}
                    onChange={(e) => setLocalDisableWeightSync(e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
            )}

            {/* Report Partial Usage toggle - only show when weight sync is disabled */}
            {localDisableWeightSync && (
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-white">{t('spoolman.reportPartialUsage')}</p>
                  <p className="text-sm text-bambu-gray">
                    {t('spoolman.reportPartialUsageDesc')}
                  </p>
                </div>
                <label className="relative inline-flex items-center cursor-pointer">
                  <input
                    type="checkbox"
                    checked={localReportPartialUsage}
                    disabled={!canConfigure}
                    onChange={(e) => setLocalReportPartialUsage(e.target.checked)}
                    className="sr-only peer"
                  />
                  <div className="w-11 h-6 bg-bambu-dark-tertiary peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-5 after:w-5 after:transition-all peer-checked:bg-bambu-green"></div>
                </label>
              </div>
            )}

            {/* Connection status */}
            <div className="pt-2 border-t border-bambu-dark-tertiary">
              <div className="flex items-center justify-between mb-3">
                <div className="flex items-center gap-2">
                  <span className="text-sm text-bambu-gray">{t('settings.status')}:</span>
                  {statusLoading ? (
                    <Loader2 className="w-4 h-4 text-bambu-gray animate-spin" />
                  ) : status?.connected ? (
                    <span className="flex items-center gap-1 text-sm text-green-500">
                      <Check className="w-4 h-4" />
                      {t('settings.spoolmanConnected')}
                    </span>
                  ) : (
                    <span className="flex items-center gap-1 text-sm text-red-500">
                      <X className="w-4 h-4" />
                      {t('settings.spoolmanDisconnected')}
                    </span>
                  )}
                </div>
                <div className="flex gap-2">
                  {/* Retry affordance only (upstream 4e40a502). Spoolman is a
                      stateless HTTP API with no session to hold open, so there
                      is nothing for a Disconnect button to disconnect: it closed
                      this process's client, any other request rebuilt it lazily,
                      and the status above silently flipped back. The enable
                      toggle is what turns the integration off. */}
                  {!status?.connected && (
                    <Button
                      size="sm"
                      onClick={() => connectMutation.mutate()}
                      disabled={!canConfigure || connectMutation.isPending || !localUrl}
                    >
                      {connectMutation.isPending ? (
                        <Loader2 className="w-4 h-4 animate-spin" />
                      ) : (
                        <Link2 className="w-4 h-4" />
                      )}
                      {t('settings.connect')}
                    </Button>
                  )}
                </div>
              </div>

              {/* Error display */}
              {connectMutation.isError && (
                <div className="mb-3 p-2 bg-red-100 dark:bg-red-500/20 border border-red-300 dark:border-red-500/50 rounded text-sm text-red-700 dark:text-red-400">
                  {(connectMutation.error as Error).message}
                </div>
              )}

              {/* Manual sync section */}
              {status?.connected && (
                <div className="space-y-3">
                  <div>
                    <p className="text-sm text-white">{t('settings.syncAmsData')}</p>
                    <p className="text-xs text-bambu-gray">
                      {t('settings.syncAmsDataDesc')}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    {/* Printer selector */}
                    <div className="relative flex-1">
                      <Select
                        className="w-full"
                        value={selectedPrinterId}
                        onChange={(e) => setSelectedPrinterId(e.target.value === 'all' ? 'all' : Number(e.target.value))}
                      >
                        <option value="all">{t('settings.allPrinters')}</option>
                        {printers?.map((printer: Printer) => (
                          <option key={printer.id} value={printer.id}>
                            {printer.name}
                          </option>
                        ))}
                      </Select>
                    </div>
                    {/* Sync button */}
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={handleSync}
                      disabled={isSyncing}
                    >
                      {isSyncing ? (
                        <Loader2 className="w-4 h-4 animate-spin" />
                      ) : (
                        <RefreshCw className="w-4 h-4" />
                      )}
                      {t('spoolman.sync')}
                    </Button>
                  </div>
                </div>
              )}

              {/* Spoolman AMS weight sync */}
              {status?.connected && (
                <div className="mt-4 pt-4 border-t border-bambu-dark-tertiary">
                  <div className="flex items-center justify-between">
                    <div>
                      <p className="text-sm text-white">{t('settings.spoolmanAmsSyncButton')}</p>
                      <p className="text-xs text-bambu-gray">{t('settings.spoolmanAmsSyncMessage')}</p>
                    </div>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setShowSpoolmanAmsSyncConfirm(true)}
                      disabled={spoolmanAmsSyncMutation.isPending}
                    >
                      {spoolmanAmsSyncMutation.isPending ? (
                        <Loader2 className="w-4 h-4 animate-spin" />
                      ) : (
                        <RefreshCw className="w-4 h-4" />
                      )}
                      {spoolmanAmsSyncMutation.isPending ? t('settings.spoolmanAmsSyncing') : t('settings.spoolmanAmsSyncButton')}
                    </Button>
                  </div>
                </div>
              )}

              {/* Native tags: copy extra.tag into them */}
              {status?.connected && status.native_tags && canCopyTags && (
                <div className="mt-4 pt-4 border-t border-bambu-dark-tertiary space-y-3">
                  <div className="flex items-center justify-between gap-4">
                    <div>
                      <p className="text-sm text-white">{t('settings.nativeTagsTitle')}</p>
                      <p className="text-xs text-bambu-gray">{t('settings.nativeTagsDesc')}</p>
                    </div>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => tagMigrationMutation.mutate(true)}
                      disabled={tagMigrationMutation.isPending}
                      className="flex-shrink-0 whitespace-nowrap"
                    >
                      {tagMigrationMutation.isPending && tagMigrationMutation.variables === true ? (
                        <Loader2 className="w-4 h-4 animate-spin" />
                      ) : (
                        <Tags className="w-4 h-4" />
                      )}
                      {t('settings.nativeTagsCheck')}
                    </Button>
                  </div>

                  {tagReport && (
                    <div className="p-2 bg-bambu-dark border border-bambu-dark-tertiary rounded text-sm space-y-2">
                      <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-0.5 text-xs">
                        <dt className="text-bambu-gray">
                          {tagReport.dry_run ? t('settings.nativeTagsToMove') : t('settings.nativeTagsCopied')}
                        </dt>
                        <dd className="text-white text-right">{tagReport.moved.length}</dd>
                        <dt className="text-bambu-gray">{t('settings.nativeTagsAlready')}</dt>
                        <dd className="text-white text-right">{tagReport.already}</dd>
                        <dt className="text-bambu-gray">{t('settings.nativeTagsSlotIds')}</dt>
                        <dd className="text-white text-right">{tagReport.slot_ids}</dd>
                        <dt className="text-bambu-gray">{t('settings.nativeTagsArchived')}</dt>
                        <dd className="text-white text-right">{tagReport.archived}</dd>
                        <dt className="text-bambu-gray">{t('settings.nativeTagsConflicts')}</dt>
                        <dd className="text-white text-right">{tagReport.conflicts.length}</dd>
                      </dl>

                      {tagReport.moved.length > 0 && (
                        <ul className="max-h-40 overflow-y-auto text-xs text-bambu-gray space-y-0.5 font-mono break-all">
                          {tagReport.moved.map((row) => (
                            <li key={`${row.spool_id}-${row.tag}`}>
                              {t('settings.nativeTagsRow', { spool: row.spool_id, tag: row.tag })}
                            </li>
                          ))}
                        </ul>
                      )}

                      {tagReport.conflicts.length > 0 && (
                        <div className="p-2 bg-amber-50 dark:bg-amber-500/10 border border-amber-300 dark:border-amber-500/30 rounded text-xs text-amber-700 dark:text-amber-400 space-y-1">
                          <ul className="max-h-40 overflow-y-auto space-y-0.5">
                            {tagReport.conflicts.map((conflict) => (
                              <li key={`${conflict.spool_id}-${conflict.tag}`} className="flex items-start gap-1.5">
                                <AlertTriangle className="w-3.5 h-3.5 flex-shrink-0 mt-px" />
                                <span className="break-all">{tagConflictText(conflict)}</span>
                              </li>
                            ))}
                          </ul>
                          <p>{t('settings.nativeTagsConflictsHint')}</p>
                        </div>
                      )}

                      {(tagReport.failed?.length ?? 0) > 0 && (
                        <div className="p-2 bg-red-50 dark:bg-red-500/10 border border-red-300 dark:border-red-500/30 rounded text-xs text-red-700 dark:text-red-400 space-y-1">
                          <p className="font-medium">{t('settings.nativeTagsFailed')}</p>
                          <ul className="max-h-40 overflow-y-auto space-y-0.5">
                            {tagReport.failed?.map((failure) => (
                              <li key={`${failure.spool_id}-${failure.tag}`} className="break-all">
                                {tagFailureText(failure)}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {tagReport.dry_run && tagReport.moved.length > 0 && (
                        <Button
                          size="sm"
                          onClick={() => tagMigrationMutation.mutate(false)}
                          disabled={tagMigrationMutation.isPending}
                        >
                          {tagMigrationMutation.isPending && tagMigrationMutation.variables === false ? (
                            <Loader2 className="w-4 h-4 animate-spin" />
                          ) : (
                            <Tags className="w-4 h-4" />
                          )}
                          {t('settings.nativeTagsMove')}
                        </Button>
                      )}
                      {tagReport.moved.length === 0 && tagReport.conflicts.length === 0 && (
                        <p className="flex items-center gap-1 text-xs text-green-600 dark:text-green-400">
                          <Check className="w-3.5 h-3.5" />
                          {t('settings.nativeTagsNothing')}
                        </p>
                      )}
                    </div>
                  )}
                </div>
              )}

              {/* Spools resized through the old form: shown, never rewritten */}
              {status?.connected && <SpoolmanSizeMismatches />}

              {/* Sync result */}
              {syncSuccess && syncResult && (
                <div className="mt-3 space-y-2">
                  {/* Main result */}
                  <div
                    className={`p-2 rounded text-sm ${
                      syncResult.success
                        ? 'bg-green-100 dark:bg-green-500/20 border border-green-300 dark:border-green-500/50 text-green-700 dark:text-green-400'
                        : 'bg-yellow-100 dark:bg-yellow-500/20 border border-yellow-300 dark:border-yellow-500/50 text-yellow-700 dark:text-yellow-400'
                    }`}
                  >
                    {syncResult.success
                      ? t('settings.spoolmanSyncResult.success', { count: syncResult.synced_count })
                      : t('settings.spoolmanSyncResult.withErrors', {
                          count: syncResult.synced_count,
                          errors: t('settings.spoolmanSyncResult.errorCount', { count: syncResult.errors.length }),
                        })}
                  </div>

                  {/* Skipped spools */}
                  {syncResult.skipped_count > 0 && (
                    <div className="p-2 bg-amber-50 dark:bg-amber-500/10 border border-amber-300 dark:border-amber-500/30 rounded text-sm">
                      <div className="flex items-center justify-between text-amber-700 dark:text-amber-400 mb-1">
                        <div className="flex items-center gap-1.5">
                          <AlertTriangle className="w-3.5 h-3.5" />
                          <span className="font-medium">
                            {t('settings.spoolmanSyncResult.skipped', { count: syncResult.skipped_count })}
                          </span>
                        </div>
                        {syncResult.skipped_count > 5 && (
                          <button
                            onClick={() => setShowAllSkipped(!showAllSkipped)}
                            className="text-xs text-amber-700 dark:text-amber-400 hover:text-amber-800 dark:hover:text-amber-300 underline"
                          >
                            {showAllSkipped ? t('settings.spoolmanSyncResult.showLess') : t('settings.spoolmanSyncResult.showAll')}
                          </button>
                        )}
                      </div>
                      <ul className="text-xs text-amber-700/90 dark:text-amber-300/80 space-y-0.5">
                        {(showAllSkipped ? syncResult.skipped : syncResult.skipped.slice(0, 5)).map((s, i) => (
                          <li key={i} className="flex items-center gap-2">
                            {s.color && (
                              <span
                                className="w-3 h-3 rounded-full border border-black/20"
                                style={{ backgroundColor: `#${s.color}` }}
                              />
                            )}
                            <span>{s.location}</span>
                            <span className="text-amber-700/70 dark:text-amber-300/60">– {t(SKIP_REASON_KEYS[s.code])}</span>
                          </li>
                        ))}
                        {!showAllSkipped && syncResult.skipped_count > 5 && (
                          <li className="text-amber-700/70 dark:text-amber-300/60 italic">
                            {t('settings.spoolmanSyncResult.andMore', { count: syncResult.skipped_count - 5 })}
                          </li>
                        )}
                      </ul>
                    </div>
                  )}

                  {/* Errors */}
                  {syncResult.errors.length > 0 && (
                    <div className="p-2 bg-red-50 dark:bg-red-500/10 border border-red-300 dark:border-red-500/30 rounded text-sm">
                      <div className="text-red-700 dark:text-red-400 font-medium mb-1">{t('settings.spoolmanSyncResult.errors')}</div>
                      <ul className="text-xs text-red-700/90 dark:text-red-300/80 space-y-0.5">
                        {syncResult.errors.map((err, i) => (
                          <li key={i}>{err}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}
      </CardContent>

      {showAmsSyncConfirm && (
        <ConfirmModal
          title={t('settings.amsSyncTitle')}
          message={t('settings.amsSyncMessage')}
          confirmText={t('settings.amsSyncButton')}
          variant="warning"
          isLoading={amsSyncMutation.isPending}
          loadingText={t('settings.amsSyncing')}
          onConfirm={() => amsSyncMutation.mutate()}
          onCancel={() => setShowAmsSyncConfirm(false)}
        />
      )}

      {pendingMode !== null && (
        <ConfirmModal
          title={t('settings.trackingModeSwitch.title')}
          message={t(pendingMode ? 'settings.trackingModeSwitch.toSpoolman' : 'settings.trackingModeSwitch.toBuiltIn')}
          confirmText={t('settings.trackingModeSwitch.confirm')}
          variant="warning"
          isLoading={modeSwitchMutation.isPending}
          onConfirm={() => modeSwitchMutation.mutate(pendingMode)}
          onCancel={() => setPendingMode(null)}
        >
          <div className="space-y-2 text-sm text-bambu-gray">
            {switchPreviewLoading || !switchPreview ? (
              <p>{t('settings.trackingModeSwitch.checking')}</p>
            ) : (
              <>
                <p>
                  {switchPreview.assignments > 0
                    ? t('settings.trackingModeSwitch.assignments', { count: switchPreview.assignments })
                    : t('settings.trackingModeSwitch.noAssignments')}
                </p>
                {switchPreview.printing.length > 0 && (
                  <p className="text-yellow-400">
                    {t('settings.trackingModeSwitch.printing', { printers: switchPreview.printing.join(', ') })}
                  </p>
                )}
              </>
            )}
          </div>
        </ConfirmModal>
      )}

      {addressPreview !== null && (
        <ConfirmModal
          title={t('settings.spoolmanAddress.title')}
          message={t('settings.spoolmanAddress.message')}
          confirmText={t('settings.spoolmanAddress.confirm')}
          variant="warning"
          isLoading={addressMutation.isPending}
          onConfirm={() => addressMutation.mutate()}
          onCancel={() => setAddressPreview(null)}
        >
          <div className="space-y-2 text-sm text-bambu-gray">
            {addressPreview.slot_bindings > 0 || addressPreview.k_links > 0 || addressPreview.threedfp_links > 0 ? (
              <>
                {addressPreview.slot_bindings > 0 && (
                  <p>{t('settings.spoolmanAddress.slotBindings', { count: addressPreview.slot_bindings })}</p>
                )}
                {addressPreview.k_links > 0 && (
                  <p>{t('settings.spoolmanAddress.kLinks', { count: addressPreview.k_links })}</p>
                )}
                {addressPreview.threedfp_links > 0 && (
                  <p>{t('settings.spoolmanAddress.threedfpLinks', { count: addressPreview.threedfp_links })}</p>
                )}
              </>
            ) : (
              <p>{t('settings.spoolmanAddress.nothing')}</p>
            )}
            {addressPreview.blocked && (
              <p className="text-yellow-400">{t('settings.spoolmanAddress.blocked')}</p>
            )}
            {addressPreview.printing.length > 0 && (
              <p className="text-yellow-400">
                {t('settings.spoolmanAddress.printing', { printers: addressPreview.printing.join(', ') })}
              </p>
            )}
          </div>
        </ConfirmModal>
      )}

      {showSpoolmanAmsSyncConfirm && (
        <ConfirmModal
          title={t('settings.spoolmanAmsSyncTitle')}
          message={t('settings.spoolmanAmsSyncMessage')}
          confirmText={t('settings.spoolmanAmsSyncButton')}
          variant="warning"
          isLoading={spoolmanAmsSyncMutation.isPending}
          loadingText={t('settings.spoolmanAmsSyncing')}
          onConfirm={() => spoolmanAmsSyncMutation.mutate()}
          onCancel={() => setShowSpoolmanAmsSyncConfirm(false)}
        />
      )}
    </Card>
  );
}
