import { useState, useEffect, useRef, useCallback } from 'react';
import { NumberInput } from './NumberInput';
import { restoreFailureText } from '../utils/restoreFailure';

import { GitRestoreModal } from './GitRestoreModal';
import { useTranslation } from 'react-i18next';
import { useQuery, useQueries, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  Play,
  Clock,
  CheckCircle,
  XCircle,
  Loader2,
  ExternalLink,
  RefreshCw,
  Download,
  Upload,
  Database,
  History,
  SkipForward,
  AlertTriangle,
  Trash2,
  RotateCcw,
} from 'lucide-react';
import { GitHubIcon, GitLabIcon } from './BrandIcons';
import { api, ApiError } from '../api/client';
import type {
  GitBackupConfig,
  GitBackupConfigCreate,
  GitBackupLog,
  GitBackupStatus,
  GitBackupTriggerResponse,
  ScheduleType,
  CloudAuthStatus,
  Printer,
  LocalBackupStatus,
  LocalBackupFile,
  LocalBackupPathCheck,
  LocalBackupFailure,
} from '../api/client';
import { Card, CardContent, CardHeader } from './Card';
import { Button } from './Button';
import { Toggle } from './Toggle';
import { ConfirmModal } from './ConfirmModal';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';
import { formatDateTime as fmtDateTime, formatRelativeTime, type DateFormat, type TimeFormat } from '../utils/date';
import { Select } from './Select';
import { NO_AUTOFILL, NO_AUTOFILL_SECRET } from '../utils/noAutofill';

type GitProvider = 'github' | 'gitlab' | 'gitea' | 'forgejo';

// Each provider names its scopes differently, so one shared hint could only
// ever be right for one of them. Forgejo's is not Gitea's despite the shared
// API: a Forgejo v15 token limited to a single repository is enough for a
// backup, and saying so is the whole point of #2775 — that token 403s on
// /user, and we used to reject it for that.
const PROVIDER_TOKEN_HINT_I18N_KEY: Record<GitProvider, string> = {
  github: 'backup.tokenHintGitHub',
  gitlab: 'backup.tokenHintGitLab',
  gitea: 'backup.tokenHintGitea',
  forgejo: 'backup.tokenHintForgejo',
};

/**
 * Wrapper that returns ``-`` for null and threads the user's date/time
 * preferences through. Replaces the old local helper that called
 * ``date.toLocaleString()`` and ignored settings entirely.
 */
function formatDateTime(dateStr: string | null, timeFormat: TimeFormat = 'system', dateFormat: DateFormat = 'system'): string {
  if (!dateStr) return '-';
  return fmtDateTime(dateStr, timeFormat, dateFormat) || '-';
}

interface StatusBadgeProps {
  status: string | null;
}

function StatusBadge({ status }: StatusBadgeProps) {
  const { t } = useTranslation();
  if (!status) return null;

  const styles: Record<string, string> = {
    success: 'bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400',
    failed: 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400',
    blocked: 'bg-orange-100 dark:bg-orange-500/20 text-orange-700 dark:text-orange-400',
    skipped: 'bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400',
    running: 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400',
  };

  const icons: Record<string, React.ReactNode> = {
    success: <CheckCircle className="w-3 h-3" />,
    failed: <XCircle className="w-3 h-3" />,
    blocked: <AlertTriangle className="w-3 h-3" />,
    skipped: <SkipForward className="w-3 h-3" />,
    running: <Loader2 className="w-3 h-3 animate-spin" />,
  };

  return (
    <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium ${styles[status] || 'bg-gray-500/20 text-gray-400'}`}>
      {icons[status]}
      {t(`backup.statusLabels.${status}`, { defaultValue: status.charAt(0).toUpperCase() + status.slice(1) })}
    </span>
  );
}

/**
 * Why a local backup failed, in the interface language. A folder diagnosis says what is wrong with the folder in the
 * path check's own words (and the toast names the folder); any other failure, and the diagnosis that knows no more
 * than the error, wraps the error's own text. Without a failure (a server that did not say) the English message.
 */
function localBackupFailureText(
  t: (key: string, options?: Record<string, unknown>) => string,
  failure: LocalBackupFailure | null | undefined,
  fallback: string,
  short = false,
): string {
  if (!failure) return fallback;
  if (failure.code === 'backup_failed' || failure.code === 'error') {
    return t('backup.scheduledLocalBackup.failed', { detail: failure.detail });
  }
  if (short) return t('backup.pathCheck.title', { path: failure.path ?? '' });
  return t(`backup.pathCheck.${failure.code}`, { path: failure.path ?? '', defaultValue: fallback });
}

export function GitBackupSettings() {
  const { isAdmin, hasPermission } = useAuth();
  return isAdmin && hasPermission('settings:read') ? <GitBackupSettingsContent /> : null;
}

function GitBackupSettingsContent() {
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const canReadSettings = hasPermission('settings:read');
  const canUpdateSettings = hasPermission('settings:update');
  const canCreateBackup = hasPermission('settings:backup');
  const canApproveGitBackup = hasPermission('git:backup');
  const canRestoreBackup = hasPermission('settings:restore');

  // Pull system time/date format so backup status timestamps follow the
  // user's preference instead of falling through to the browser locale.
  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    staleTime: 60_000,
  });
  const timeFormat = (settings?.time_format ?? 'system') as TimeFormat;
  const dateFormat = (settings?.date_format ?? 'system') as DateFormat;

  // Local state for form
  const [showGitRestore, setShowGitRestore] = useState(false);
  const [provider, setProvider] = useState<GitProvider>('github');
  const [apiBaseUrl, setApiBaseUrl] = useState('');
  const [repoUrl, setRepoUrl] = useState('');
  const [accessToken, setAccessToken] = useState('');
  const [branch, setBranch] = useState('main');
  const [scheduleEnabled, setScheduleEnabled] = useState(false);
  const [scheduleType, setScheduleType] = useState<ScheduleType>('daily');
  const [backupKProfiles, setBackupKProfiles] = useState(true);
  const [backupCloudProfiles, setBackupCloudProfiles] = useState(true);
  const [backupSettings, setBackupSettings] = useState(false);
  const [backupSpools, setBackupSpools] = useState(false);
  const [backupArchives, setBackupArchives] = useState(false);
  const [enabled, setEnabled] = useState(true);

  // Local backup (manual download) state
  const [isExporting, setIsExporting] = useState(false);
  const [isRestoring, setIsRestoring] = useState(false);

  // Scheduled local backup state (#884)
  const [localBackupPath, setLocalBackupPath] = useState('');
  const [scheduledRestoreFile, setScheduledRestoreFile] = useState<string | null>(null);
  const [scheduledDeleteFile, setScheduledDeleteFile] = useState<string | null>(null);
  const { data: localBackupStatus, refetch: refetchLocalStatus } = useQuery<LocalBackupStatus>({
    queryKey: ['local-backup-status'],
    queryFn: () => api.getLocalBackupStatus(),
    refetchInterval: 30000,
    enabled: canReadSettings,
  });
  const { data: localBackups, refetch: refetchLocalBackups } = useQuery<LocalBackupFile[]>({
    queryKey: ['local-backup-files'],
    queryFn: () => api.listLocalBackups(),
    refetchInterval: 30000,
    enabled: canReadSettings,
  });
  // Probe the output directory with a real write when the card opens and after
  // the path is saved. An unwritable path (a NAS share outside the systemd
  // unit's ReadWritePaths, say) otherwise only surfaces as a failed backup
  // hours later, reported as a bare errno (#2544). Only worth asking for when
  // scheduled backups are actually on — the probe does real filesystem I/O.
  const { data: localBackupPathCheck, refetch: refetchLocalPathCheck } = useQuery<LocalBackupPathCheck>({
    queryKey: ['local-backup-path-check'],
    queryFn: () => api.checkLocalBackupPath(),
    enabled: canCreateBackup && localBackupStatus?.enabled === true,
  });

  const handleLocalBackupDownload = async (filename: string) => {
    try {
      const blob = await api.downloadLocalBackup(filename);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (error) {
      showToast(t('backup.scheduledLocalBackup.downloadFailed', {
        message: error instanceof Error ? error.message : t('common.unknownError'),
      }), 'error');
    }
  };
  useEffect(() => {
    if (localBackupStatus?.path !== undefined) {
      setLocalBackupPath(localBackupStatus.path);
    }
  }, [localBackupStatus?.path]);
  const [operationStatus, setOperationStatus] = useState<string>('');
  const [showRestoreConfirm, setShowRestoreConfirm] = useState(false);
  const [restoreFile, setRestoreFile] = useState<File | null>(null);
  const [restoreResult, setRestoreResult] = useState<{ success: boolean; message: string } | null>(null);
  const [calibrationConfirmation, setCalibrationConfirmation] = useState<{
    source: File | string; receipt: string; message: string; count: number;
  } | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const runZipRestore = async (source: File | string, receipt?: string) => {
    setIsRestoring(true);
    setRestoreResult(null);
    setOperationStatus(t('backup.restoringBackup'));
    try {
      const result = typeof source === 'string'
        ? await api.restoreLocalBackup(source, receipt)
        : await api.importBackup(source, receipt);
      if ('code' in result && result.code === 'calibration_restore_confirmation_required'
        && 'receipt' in result && typeof result.receipt === 'string'
        && 'duplicateGroups' in result && typeof result.duplicateGroups === 'number') {
        setCalibrationConfirmation({ source, receipt: result.receipt, message: result.message || '', count: result.duplicateGroups });
        return;
      }
      const success = result.success !== false;
      const message = success ? result.message || t('backup.backupRestoredRestart') : restoreFailureText({ ...result, success }, t);
      setRestoreResult({ success, message });
      showToast(message, success ? 'success' : 'error');
    } catch (error) {
      if (error instanceof ApiError && error.code === 'calibration_restore_confirmation_required'
        && error.calibrationReceipt && error.duplicateGroups) {
        setCalibrationConfirmation({ source, receipt: error.calibrationReceipt, message: error.message, count: error.duplicateGroups });
        return;
      }
      const message = error instanceof Error ? error.message : t('backup.failedToRestore');
      setRestoreResult({ success: false, message });
      showToast(message, 'error');
    } finally {
      setIsRestoring(false);
      setOperationStatus('');
      setRestoreFile(null);
    }
  };

  // Block navigation while backup/restore is in progress
  useEffect(() => {
    const isOperationInProgress = isExporting || isRestoring;

    if (isOperationInProgress) {
      const handleBeforeUnload = (e: BeforeUnloadEvent) => {
        e.preventDefault();
        e.returnValue = 'A backup operation is in progress. Are you sure you want to leave?';
        return e.returnValue;
      };

      window.addEventListener('beforeunload', handleBeforeUnload);
      return () => window.removeEventListener('beforeunload', handleBeforeUnload);
    }
  }, [isExporting, isRestoring]);

  // Test connection state
  const [testLoading, setTestLoading] = useState(false);
  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null);
  // Inline save-error banner — the "repository is not private" rejection
  // returned by POST/PATCH /config carries the full list of credentials at
  // risk (~250 chars) which clips badly in a toast. Render it inline above
  // the test-result block instead. Cleared on success, on the next save
  // attempt, and when the user edits URL / token / provider (the three
  // fields whose changes invalidate the privacy check). Upstream Bambuddy
  // commit 48a7024b.
  const [saveError, setSaveError] = useState<string | null>(null);

  // Auto-save debounce
  const autoSaveTimerRef = useRef<NodeJS.Timeout | null>(null);
  const clearingTokenRef = useRef(false);
  const isInitializedRef = useRef(false);
  const connectionVersion = useRef(0);
  const savedConnectionVersion = useRef(0);
  const editConnection = (edit: () => void) => { connectionVersion.current += 1; edit(); };

  // Provider display name
  const providerName =
    provider === 'github'
      ? 'GitHub'
      : provider === 'gitlab'
        ? 'GitLab'
        : provider === 'gitea'
          ? 'Gitea'
          : 'Forgejo';
  // Gitea + Forgejo render with the GitHub icon as a placeholder until we ship
  // dedicated brand icons — both projects use a Git Data API derived from
  // GitHub's, so the visual cue is closer to GitHub than to GitLab.
  const ProviderIcon =
    provider === 'github'
      ? GitHubIcon
      : provider === 'gitlab'
        ? GitLabIcon
        : GitHubIcon;

  // Queries
  const { data: config, isLoading: configLoading } = useQuery<GitBackupConfig | null>({
    queryKey: ['git-backup-config'],
    queryFn: api.getGitBackupConfig,
  });

  const { data: status } = useQuery<GitBackupStatus>({
    queryKey: ['git-backup-status'],
    queryFn: api.getGitBackupStatus,
    refetchInterval: (query) => query.state.data?.is_running ? 500 : 10000, // Poll fast during backup
  });

  const { data: logs } = useQuery<GitBackupLog[]>({
    queryKey: ['git-backup-logs'],
    queryFn: () => api.getGitBackupLogs(20),
  });

  const { data: cloudStatus } = useQuery<CloudAuthStatus>({
    queryKey: ['cloud-status'],
    queryFn: api.getCloudStatus,
  });

  // Fetch printers and their statuses for K-profile availability
  const { data: printers } = useQuery<Printer[]>({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  // Fetch printer statuses from API (not just cache) to get accurate connection status
  const printerStatusQueries = useQueries({
    queries: (printers ?? []).map(printer => ({
      queryKey: ['printerStatus', printer.id],
      queryFn: () => api.getPrinterStatus(printer.id),
      staleTime: 10000, // Consider stale after 10s
      refetchInterval: 30000, // Refresh every 30s
    })),
  });

  const printerStatuses = (printers ?? []).map((printer, index) => ({
    printer,
    connected: printerStatusQueries[index]?.data?.connected ?? false,
  }));

  const totalPrinters = printerStatuses.length;
  const connectedPrinters = printerStatuses.filter(p => p.connected).length;
  const noPrintersConnected = totalPrinters > 0 && connectedPrinters === 0;
  const somePrintersDisconnected = connectedPrinters > 0 && connectedPrinters < totalPrinters;

  // Current admission state wins over historical attempt status. A successful
  // admin re-save/regrant can clear the warning before the next scheduled run.
  const approvalRequired = status?.approval_required ?? config?.approval_required ?? false;
  const blockedReason = status ? status.blocked_reason : config?.blocked_reason;
  const approvalReasonKey = blockedReason === 'approver_not_authorized'
    ? 'backup.approval.approverNotAuthorized' : 'backup.approval.required';
  const lastAttemptAt = status ? status.last_backup_at : config?.last_backup_at;
  const lastSuccessfulAt = status ? status.last_successful_backup_at : config?.last_successful_backup_at;

  // Initialize form from config
  useEffect(() => {
    if (config) {
      if (connectionVersion.current === savedConnectionVersion.current) {
        setProvider((config.provider as GitProvider) || 'github');
        setApiBaseUrl(config.api_base_url || '');
        setRepoUrl(config.repository_url);
        setAccessToken('');
      }
      setBranch(config.branch);
      setScheduleEnabled(config.schedule_enabled);
      setScheduleType(config.schedule_type);
      setBackupKProfiles(config.backup_kprofiles);
      setBackupCloudProfiles(config.backup_cloud_profiles);
      setBackupSettings(config.backup_settings);
      setBackupSpools(config.backup_spools);
      setBackupArchives(config.backup_archives);
      setEnabled(config.enabled);
      // Mark as initialized after a tick to avoid auto-save on initial load
      setTimeout(() => { isInitializedRef.current = true; }, 100);
    }
  }, [config]);

  // Scheduling and payload preferences autosave against the committed pair.
  // Connection drafts are explicit saves, and testing never queues persistence.
  const autoSave = useCallback(async () => {
    if (!config?.has_token || clearingTokenRef.current) return;
    try {
      await api.updateGitBackupConfig({ branch, schedule_enabled: scheduleEnabled, schedule_type: scheduleType,
        backup_kprofiles: backupKProfiles, backup_cloud_profiles: backupCloudProfiles, backup_settings: backupSettings,
        backup_spools: backupSpools, backup_archives: backupArchives, enabled });
      setSaveError(null);
      queryClient.invalidateQueries({ queryKey: ['git-backup-config'] });
      queryClient.invalidateQueries({ queryKey: ['git-backup-status'] });
      showToast(t('backup.settingsSaved'));
    } catch (error) {
      const message = (error as Error).message;
      setSaveError(message);
      showToast(t('backup.failedToSave', { message }), 'error');
    }
  }, [config?.has_token, branch, scheduleEnabled, scheduleType, backupKProfiles, backupCloudProfiles, backupSettings,
    backupSpools, backupArchives, enabled, queryClient, showToast, t]);

  useEffect(() => {
    if (!isInitializedRef.current || !config?.has_token || clearingTokenRef.current) return;
    if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current);
    autoSaveTimerRef.current = setTimeout(() => autoSave(), 500);
    return () => { if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current); };
  }, [autoSave, config?.has_token]);

  const connectionChanged = !!config && (provider !== config.provider || repoUrl !== config.repository_url ||
    apiBaseUrl !== (config.api_base_url || '') || accessToken !== '');
  const saveConnectionMutation = useMutation({
    mutationFn: ({ draft }: { draft: Partial<GitBackupConfigCreate>; version: number }) => api.updateGitBackupConfig(draft),
    onSuccess: (_data, submitted) => {
      if (connectionVersion.current === submitted.version) {
        savedConnectionVersion.current = submitted.version;
        setAccessToken('');
      }
      setSaveError(null);
      queryClient.invalidateQueries({ queryKey: ['git-backup-config'] });
      queryClient.invalidateQueries({ queryKey: ['git-backup-status'] });
      showToast(t('backup.settingsSaved'));
    },
    onError: (error: Error) => { setSaveError(error.message); showToast(error.message, 'error'); },
  });
  const saveConnection = () => saveConnectionMutation.mutate({ version: connectionVersion.current, draft: {
    provider, repository_url: repoUrl,
    api_base_url: config?.api_base_url_private && !apiBaseUrl ? undefined : apiBaseUrl || null,
    ...(accessToken ? { access_token: accessToken, secret_actions: { access_token: 'replace' as const } }
      : config?.has_token ? { secret_actions: { access_token: 'keep' as const } } : {}),
  } });

  // Mutations
  const saveConfigMutation = useMutation({
    mutationFn: (data: GitBackupConfigCreate) => api.saveGitBackupConfig(data),
    onSuccess: () => {
      savedConnectionVersion.current = connectionVersion.current;
      setSaveError(null);
      queryClient.invalidateQueries({ queryKey: ['git-backup-config'] });
      queryClient.invalidateQueries({ queryKey: ['git-backup-status'] });
      showToast(t('backup.gitBackupEnabled', { provider: providerName }));
      setAccessToken('');
      isInitializedRef.current = true;
    },
    onError: (error: Error) => {
      setSaveError(error.message);
      showToast(t('backup.failedToSave', { message: error.message }), 'error');
    },
  });

  const triggerBackupMutation = useMutation<GitBackupTriggerResponse, Error>({
    mutationFn: api.triggerGitBackup,
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['git-backup-status'] });
      queryClient.invalidateQueries({ queryKey: ['git-backup-logs'] });
      if (result.success) {
        if (result.files_changed > 0) {
          showToast(t('backup.backupCompleteFiles', { count: result.files_changed }));
        } else {
          showToast(t('backup.backupSkippedNoChanges'));
        }
      } else {
        showToast(t('backup.backupFailed2', { message: result.message }), 'error');
      }
    },
    onError: (error: Error) => {
      showToast(t('backup.backupFailed2', { message: error.message }), 'error');
    },
  });

  const clearLogsMutation = useMutation<{ deleted: number; message: string }, Error>({
    mutationFn: () => api.clearGitBackupLogs(0),
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['git-backup-logs'] });
      showToast(t('backup.clearedLogs', { count: result.deleted }));
    },
    onError: (error: Error) => {
      showToast(t('backup.failedToClearLogs', { message: error.message }), 'error');
    },
  });

  const handleTestConnection = async () => {
    setTestLoading(true);
    setTestResult(null);
    try {
      let result;
      // If user entered a new token, test with those credentials
      if (accessToken) {
        if (!repoUrl) {
          showToast(t('backup.enterRepoUrl'), 'error');
          setTestLoading(false);
          return;
        }
        result = await api.testGitConnection(repoUrl, accessToken, provider, apiBaseUrl || undefined, { token: 'replace' });
      } else if (config?.has_token) {
        // Resolve this draft destination against the stored token. A changed
        // target requires a replacement before any provider receives it.
        result = await api.testGitConnection(repoUrl, undefined, provider, apiBaseUrl || undefined, { token: 'keep' });
      } else {
        showToast(t('backup.enterRepoAndToken'), 'error');
        setTestLoading(false);
        return;
      }
      setTestResult({ success: result.success, message: result.message });
    } catch (error) {
      setTestResult({ success: false, message: (error as Error).message });
    } finally {
      setTestLoading(false);
    }
  };

  // Initial setup save (only for new configs)
  const handleInitialSetup = () => {
    if (!repoUrl) {
      showToast(t('backup.repoRequired'), 'error');
      return;
    }
    if (!accessToken) {
      showToast(t('backup.tokenRequired'), 'error');
      return;
    }

    saveConfigMutation.mutate({
      repository_url: repoUrl,
      access_token: accessToken,
      branch,
      schedule_enabled: scheduleEnabled,
      schedule_type: scheduleType,
      backup_kprofiles: backupKProfiles,
      backup_cloud_profiles: backupCloudProfiles,
      backup_settings: backupSettings,
      backup_spools: backupSpools,
      backup_archives: backupArchives,
      enabled,
      provider,
      api_base_url: config?.api_base_url_private && !apiBaseUrl ? undefined : apiBaseUrl || null,
    });
  };

  if (configLoading) {
    return (
      <div className="flex items-center justify-center py-12">
        <Loader2 className="w-8 h-8 animate-spin text-bambu-green" />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Git Backup */}
      <div className="space-y-4">
        <Card id="card-git-backup">
          <CardHeader>
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <ProviderIcon className="w-5 h-5 text-gray-400" />
                <h2 className="text-lg font-semibold text-white">{t('backup.gitBackup')}</h2>
              </div>
              {config && (
                <div className="flex items-center gap-2">
                  <span className="text-sm text-bambu-gray">{t('backup.enabled')}</span>
                  <Toggle
                    checked={enabled}
                    onChange={setEnabled}
                  />
                </div>
              )}
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
                <p className="text-sm text-bambu-gray">
                  {t('backup.gitDescription')}
                </p>
                {approvalRequired && (
                  <div role="alert" className="rounded-lg border border-orange-500/40 bg-orange-500/10 p-3 space-y-2 text-sm text-orange-800 dark:text-orange-300">
                    <p className="font-medium flex items-center gap-2"><AlertTriangle className="w-4 h-4 shrink-0" />{t('backup.approval.title')}</p>
                    <p>{t(approvalReasonKey)}</p>
                    <p>{t('backup.approval.reviewHint')}</p>
                    <a href="/settings?tab=backup" className="underline">{t('backup.approval.openSettings')}</a>
                  </div>
                )}

                {/* Provider selector */}
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">
                    {t('backup.providerLabel')}
                  </label>
                  <div className="flex gap-3">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="provider"
                        value="github"
                        checked={provider === 'github'}
                        onChange={() => { editConnection(() => setProvider('github')); setTestResult(null); setSaveError(null); }}
                        className="accent-bambu-green w-4 h-4 text-bambu-green focus:ring-bambu-green bg-bambu-dark border-bambu-dark-tertiary"
                      />
                      <GitHubIcon className="w-4 h-4 text-white" />
                      <span className="text-sm text-white">{t('backup.providerGitHub')}</span>
                    </label>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="provider"
                        value="gitlab"
                        checked={provider === 'gitlab'}
                        onChange={() => { editConnection(() => setProvider('gitlab')); setTestResult(null); setSaveError(null); }}
                        className="accent-bambu-green w-4 h-4 text-bambu-green focus:ring-bambu-green bg-bambu-dark border-bambu-dark-tertiary"
                      />
                      <GitLabIcon className="w-4 h-4 text-white" />
                      <span className="text-sm text-white">{t('backup.providerGitLab')}</span>
                    </label>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="provider"
                        value="gitea"
                        checked={provider === 'gitea'}
                        onChange={() => { editConnection(() => setProvider('gitea')); setTestResult(null); setSaveError(null); }}
                        className="accent-bambu-green w-4 h-4 text-bambu-green focus:ring-bambu-green bg-bambu-dark border-bambu-dark-tertiary"
                      />
                      <GitHubIcon className="w-4 h-4 text-white" />
                      <span className="text-sm text-white">{t('backup.providerGitea')}</span>
                    </label>
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="provider"
                        value="forgejo"
                        checked={provider === 'forgejo'}
                        onChange={() => { editConnection(() => setProvider('forgejo')); setTestResult(null); setSaveError(null); }}
                        className="accent-bambu-green w-4 h-4 text-bambu-green focus:ring-bambu-green bg-bambu-dark border-bambu-dark-tertiary"
                      />
                      <GitHubIcon className="w-4 h-4 text-white" />
                      <span className="text-sm text-white">{t('backup.providerForgejo')}</span>
                    </label>
                  </div>
                </div>

                {/* GitLab API Base URL */}
                {provider === 'gitlab' && (
                  <div>
                    <label className="block text-sm text-bambu-gray mb-1">
                      {t('backup.apiBaseUrlLabel')}
                    </label>
                    <input
                      {...NO_AUTOFILL}
                      type="text"
                      value={apiBaseUrl}
                      onChange={(e) => { editConnection(() => setApiBaseUrl(e.target.value)); setTestResult(null); }}
                      placeholder={t('backup.apiBaseUrlPlaceholder')}
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                    />
                    <p className="text-xs text-bambu-gray mt-1">
                      {config?.api_base_url_private ? t('backup.privateApiBaseHint') : t('backup.apiBaseUrlHint')}
                    </p>
                  </div>
                )}

                {/* Repository URL */}
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">
                    {t('backup.repositoryUrl')}
                  </label>
                  <input
                    {...NO_AUTOFILL}
                    type="text"
                    value={repoUrl}
                    onChange={(e) => { editConnection(() => setRepoUrl(e.target.value)); setTestResult(null); setSaveError(null); }}
                    placeholder={
                      provider === 'github'
                        ? 'https://github.com/username/repo'
                        : provider === 'gitlab'
                          ? 'https://gitlab.com/group/project'
                          : 'https://your-host/owner/repo'
                    }
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                </div>

                {/* Access Token */}
                <div>
                  <label className="block text-sm text-bambu-gray mb-1">
                    {t('backup.personalAccessToken')} {config?.has_token && <span className="text-green-700 dark:text-green-400">{t('backup.tokenSaved')}</span>}
                  </label>
                  <input
                    {...NO_AUTOFILL_SECRET}
                    type="password"
                    value={accessToken}
                    onChange={(e) => { editConnection(() => setAccessToken(e.target.value)); setTestResult(null); setSaveError(null); }}
                    placeholder={
                      config?.has_token
                        ? t('backup.enterNewToken')
                        : provider === 'github'
                          ? 'ghp_xxxxxxxxxxxx'
                          : provider === 'gitlab'
                            ? 'glpat-xxxxxxxxxxxx'
                            : 'token (Gitea / Forgejo personal access token)'
                    }
                    className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                  />
                  <p className="text-xs text-bambu-gray mt-1">
                    {t(PROVIDER_TOKEN_HINT_I18N_KEY[provider])}
                  </p>
                  {config?.has_token && (
                    <Button variant="secondary" onClick={async () => {
                      clearingTokenRef.current = true;
                      if (autoSaveTimerRef.current) clearTimeout(autoSaveTimerRef.current);
                      try {
                        await api.updateGitBackupConfig({ enabled: false, schedule_enabled: false, secret_actions: { access_token: 'clear' } });
                        savedConnectionVersion.current = ++connectionVersion.current;
                        setAccessToken('');
                        setEnabled(false);
                        setScheduleEnabled(false);
                        await queryClient.invalidateQueries({ queryKey: ['git-backup-config'] });
                        await queryClient.invalidateQueries({ queryKey: ['git-backup-status'] });
                      } catch (error) {
                        showToast((error as Error).message, 'error');
                      } finally {
                        clearingTokenRef.current = false;
                      }
                    }}>{t('backup.clearToken')}</Button>
                  )}
                </div>

            {/* Branch - inline with schedule */}
            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('backup.branch')}</label>
                <input
                  type="text"
                  value={branch}
                  onChange={(e) => setBranch(e.target.value)}
                  placeholder="main"
                  className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
                />
              </div>
              <div>
                <label className="block text-sm text-bambu-gray mb-1">{t('backup.autoBackup')}</label>
                <Select
                  className="w-full"
                  value={scheduleEnabled ? scheduleType : 'disabled'}
                  onChange={(e) => {
                    if (e.target.value === 'disabled') {
                      setScheduleEnabled(false);
                    } else {
                      setScheduleEnabled(true);
                      setScheduleType(e.target.value as ScheduleType);
                    }
                  }}
                >
                  <option value="disabled">{t('backup.manualOnly')}</option>
                  <option value="hourly">{t('backup.hourly')}</option>
                  <option value="daily">{t('backup.daily')}</option>
                  <option value="weekly">{t('backup.weekly')}</option>
                </Select>
              </div>
            </div>

            {/* What to backup */}
            <div>
              <label className="block text-sm text-bambu-gray mb-2">{t('backup.includeInBackup')}</label>
              <div className="space-y-2">
                <label className={`flex items-start gap-2 ${noPrintersConnected ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}>
                  <input
                    type="checkbox"
                    checked={backupKProfiles}
                    onChange={(e) => setBackupKProfiles(e.target.checked)}
                    className="accent-bambu-green w-4 h-4 mt-0.5 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                    disabled={noPrintersConnected}
                  />
                  <div className="flex-1">
                    <div className="flex items-center gap-2">
                      <span className={`text-sm ${noPrintersConnected ? 'text-bambu-gray' : 'text-white'}`}>{t('backup.kProfiles')}</span>
                      {noPrintersConnected && (
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-xs bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400">
                          <AlertTriangle className="w-3 h-3" />
                          {t('backup.noPrintersConnected')}
                        </span>
                      )}
                      {somePrintersDisconnected && (
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-xs bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400">
                          <AlertTriangle className="w-3 h-3" />
                          {t('backup.printersConnected', { connected: connectedPrinters, total: totalPrinters })}
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-bambu-gray">{t('backup.kProfilesDescription')}</p>
                  </div>
                </label>
                <label className={`flex items-start gap-2 ${!cloudStatus?.is_authenticated ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}>
                  <input
                    type="checkbox"
                    checked={backupCloudProfiles}
                    onChange={(e) => setBackupCloudProfiles(e.target.checked)}
                    className="accent-bambu-green w-4 h-4 mt-0.5 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                    disabled={!cloudStatus?.is_authenticated}
                  />
                  <div>
                    <div className="flex items-center gap-2">
                      <span className={`text-sm ${cloudStatus?.is_authenticated ? 'text-white' : 'text-bambu-gray'}`}>{t('backup.cloudProfiles')}</span>
                      {!cloudStatus?.is_authenticated && (
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-xs bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400">
                          <AlertTriangle className="w-3 h-3" />
                          {t('backup.cloudLoginRequiredShort')}
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-bambu-gray">{t('backup.cloudProfilesDescription')}</p>
                  </div>
                </label>
                <label className="flex items-start gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={backupSettings}
                    onChange={(e) => setBackupSettings(e.target.checked)}
                    className="accent-bambu-green w-4 h-4 mt-0.5 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <div>
                    <span className="text-white text-sm">{t('backup.appSettings')}</span>
                    <p className="text-xs text-bambu-gray">{t('backup.appSettingsDescription')}</p>
                  </div>
                </label>
                <label className="flex items-start gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={backupSpools}
                    onChange={(e) => setBackupSpools(e.target.checked)}
                    className="accent-bambu-green w-4 h-4 mt-0.5 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <div>
                    <span className="text-white text-sm">{t('backup.backupSpools')}</span>
                    <p className="text-xs text-bambu-gray">{t('backup.backupSpoolsHint')}</p>
                  </div>
                </label>
                <label className="flex items-start gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={backupArchives}
                    onChange={(e) => setBackupArchives(e.target.checked)}
                    className="accent-bambu-green w-4 h-4 mt-0.5 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <div>
                    <span className="text-white text-sm">{t('backup.backupArchives')}</span>
                    <p className="text-xs text-bambu-gray">{t('backup.backupArchivesHint')}</p>
                  </div>
                </label>
              </div>
            </div>

            {/* Test + Status + Actions */}
            <div className="border-t border-bambu-dark-tertiary pt-4 space-y-3">
              {/* Status line */}
              {status?.configured && (
                <div className="flex items-center justify-between text-sm">
                  <div className="flex items-center gap-2 text-bambu-gray">
                    {status.last_backup_at ? (
                      <>
                        <span>{t('backup.approval.lastAttempt')} {formatDateTime(status.last_backup_at, timeFormat, dateFormat)}</span>
                        <StatusBadge status={status.last_backup_status} />
                      </>
                    ) : (
                      <span>{t('backup.approval.noAttempts')}</span>
                    )}
                  </div>
                  {status.next_scheduled_run && (
                    <span className="text-bambu-gray">
                      <Clock className="w-3 h-3 inline mr-1" />
                      {t('backup.next')} {formatRelativeTime(status.next_scheduled_run, 'system', t)}
                    </span>
                  )}
                </div>
              )}

              {(config || status?.configured) && (
                <p className="text-sm text-bambu-gray">
                  {t('backup.approval.lastSuccess')} {lastSuccessfulAt
                    ? formatDateTime(lastSuccessfulAt, timeFormat, dateFormat) : t('backup.approval.noSuccess')}
                  {!status?.configured && <span className="block">{t('backup.approval.lastAttempt')} {lastAttemptAt
                    ? formatDateTime(lastAttemptAt, timeFormat, dateFormat) : t('backup.approval.noAttempts')}</span>}
                </p>
              )}

              {/* Save error banner — full message, whitespace preserved so
                  the "repository must be private" credentials list reads. */}
              {saveError && (
                <div className="text-sm bg-red-500/10 border border-red-500/40 rounded-lg px-3 py-2 text-red-700 dark:text-red-300 whitespace-pre-wrap">
                  {saveError}
                </div>
              )}

              {/* Test result */}
              {testResult && (
                <div className={`text-sm flex items-center gap-1 ${testResult.success ? 'text-green-700 dark:text-green-400' : 'text-red-700 dark:text-red-400'}`}>
                  {testResult.success ? <CheckCircle className="w-4 h-4" /> : <XCircle className="w-4 h-4" />}
                  {testResult.message}
                </div>
              )}

              <p className="text-xs text-bambu-gray">{t('settings.credentials.draftHint')}</p>
              {config && <Button variant="secondary" onClick={saveConnection}
                disabled={!connectionChanged || saveConnectionMutation.isPending || !repoUrl}>
                {t('settings.credentials.saveConnection')}
              </Button>}
              {approvalRequired && config && canApproveGitBackup && (
                <Button variant="primary" onClick={saveConnection}
                  disabled={saveConnectionMutation.isPending || !repoUrl || status?.is_running || status?.restore_running}>
                  {saveConnectionMutation.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
                  {t('backup.approval.resave')}
                </Button>
              )}
              {/* Action buttons */}
              <div className="flex flex-wrap items-center gap-2">
                {status?.configured ? (
                  <>
                    {(triggerBackupMutation.isPending || status.is_running) ? (
                      <div className="flex items-center gap-2 text-bambu-green">
                        <Loader2 className="w-4 h-4 animate-spin" />
                        <span className="text-sm">{status.progress || t('backup.startingBackup')}</span>
                      </div>
                    ) : (
                      <>
                        <Button
                          variant="primary"
                          size="sm"
                          onClick={() => triggerBackupMutation.mutate()}
                          disabled={!config?.enabled}
                        >
                          <Play className="w-4 h-4" />
                          {t('backup.backupNow')}
                        </Button>
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={handleTestConnection}
                          disabled={testLoading}
                        >
                          {testLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
                          {t('backup.test')}
                        </Button>
                        {/* Read side of the same repository. Disabled while a
                            restore is already running — the two would rewrite
                            the same rows. */}
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() => setShowGitRestore(true)}
                          disabled={status.restore_running}
                        >
                          <RotateCcw className="w-4 h-4" />
                          {t('backup.restoreFromGit.button')}
                        </Button>
                      </>
                    )}
                  </>
                ) : (
                  <>
                    <Button
                      variant="primary"
                      size="sm"
                      onClick={handleInitialSetup}
                      disabled={saveConfigMutation.isPending || !repoUrl || !accessToken}
                    >
                      {saveConfigMutation.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <CheckCircle className="w-4 h-4" />}
                      {t('backup.enableBackup')}
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={handleTestConnection}
                      disabled={testLoading || !repoUrl || !accessToken}
                    >
                      {testLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <RefreshCw className="w-4 h-4" />}
                      {t('backup.testConnection')}
                    </Button>
                  </>
                )}
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Backup History - only show if configured and has logs */}
        {logs && logs.length > 0 && (
          <Card id="card-backup-history">
            <CardHeader>
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <History className="w-5 h-5 text-gray-400" />
                  <h2 className="text-lg font-semibold text-white">{t('backup.history')}</h2>
                </div>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => clearLogsMutation.mutate()}
                  disabled={clearLogsMutation.isPending}
                >
                  <Trash2 className="w-4 h-4" />
                  {t('backup.clear')}
                </Button>
              </div>
            </CardHeader>
            <CardContent>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-bambu-gray border-b border-bambu-dark-tertiary">
                      <th className="text-left py-2 px-2">{t('backup.date')}</th>
                      <th className="text-left py-2 px-2">{t('backup.status')}</th>
                      <th className="text-left py-2 px-2">{t('backup.commit')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {logs.slice(0, 10).map((log) => (
                      <tr key={log.id} className="border-b border-bambu-dark-tertiary/50 hover:bg-bambu-dark-secondary">
                        <td className="py-2 px-2 text-white">{formatDateTime(log.started_at, timeFormat, dateFormat)}</td>
                        <td className="py-2 px-2">
                          <StatusBadge status={log.status} />
                          {log.status === 'blocked' && <p className="text-xs text-bambu-gray mt-1">{t(log.reason_code === 'approver_not_authorized'
                            ? 'backup.approval.approverNotAuthorized' : 'backup.approval.required')}</p>}
                          {log.scheduled_for && <p className="text-xs text-bambu-gray mt-1">{t('backup.approval.scheduledFor')} {formatDateTime(log.scheduled_for, timeFormat, dateFormat)}</p>}
                        </td>
                        <td className="py-2 px-2">
                          {log.commit_sha ? (
                            <a
                              href={`${config?.repository_url}/commit/${log.commit_sha}`}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="text-bambu-green hover:underline inline-flex items-center gap-1"
                            >
                              {log.commit_sha.substring(0, 7)}
                              <ExternalLink className="w-3 h-3" />
                            </a>
                          ) : (
                            <span className="text-bambu-gray">-</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        )}
      </div>

      {/* Local Backup */}
      <div className="space-y-4">
        <Card id="card-local-backup">
          <CardHeader>
            <div className="flex items-center gap-2">
              <Database className="w-5 h-5 text-gray-400" />
              <h2 className="text-lg font-semibold text-white">{t('backup.localBackup')}</h2>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <p className="text-sm text-bambu-gray">
              {t('backup.localBackupDescription')}
            </p>

            {/* Export */}
            <div className="flex items-center justify-between py-3 border-b border-bambu-dark-tertiary">
              <div>
                <p className="text-white">{t('backup.downloadBackupLabel')}</p>
                <p className="text-sm text-bambu-gray">
                  {t('backup.completeBackupZip')}
                </p>
              </div>
              <Button
                variant="secondary"
                size="sm"
                // A local backup holds the same lock: a download now would only be refused (upstream 0be75e14a).
                disabled={!canCreateBackup || isExporting || isRestoring || localBackupStatus?.is_running === true}
                onClick={async () => {
                  setIsExporting(true);
                  setOperationStatus(t('backup.preparingBackup'));
                  try {
                    setOperationStatus(t('backup.creatingArchive'));
                    const { blob, filename, residualObjects } = await api.exportBackup();
                    setOperationStatus(t('backup.downloadingFile'));
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement('a');
                    a.href = url;
                    a.download = filename;
                    a.click();
                    URL.revokeObjectURL(url);
                    if (residualObjects) showToast(t('backup.schemaResidualBackup', { count: residualObjects }), 'warning');
                    else showToast(t('backup.backupDownloaded'));
                  } catch (e) {
                    if (e instanceof ApiError && e.status === 409) {
                      showToast(t('backup.scheduledLocalBackup.busy'), 'warning');
                    } else {
                      showToast(t('backup.failedToCreateBackup', { message: e instanceof Error ? e.message : t('common.unknownError') }), 'error');
                    }
                  } finally {
                    setIsExporting(false);
                    setOperationStatus('');
                  }
                }}
              >
                <Download className="w-4 h-4" />
                {t('backup.download')}
              </Button>
            </div>

            {/* Import */}
            <div className="flex items-center justify-between py-3 border-b border-bambu-dark-tertiary">
              <div>
                <p className="text-white">{t('backup.restoreBackup')}</p>
                <p className="text-sm text-bambu-gray">
                  {t('backup.restoreDescription')}
                </p>
                <p className="text-xs text-bambu-gray-light mt-1">
                  {t('backup.restoreNote')}
                </p>
              </div>
              <input
                ref={fileInputRef}
                type="file"
                accept=".zip"
                className="hidden"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) {
                    setRestoreFile(file);
                    setShowRestoreConfirm(true);
                  }
                  e.target.value = '';
                }}
              />
              <Button
                variant="secondary"
                size="sm"
                disabled={!canRestoreBackup || isRestoring || isExporting}
                onClick={() => fileInputRef.current?.click()}
              >
                <Upload className="w-4 h-4" />
                {t('backup.restore')}
              </Button>
            </div>

            {/* Restore result message */}
            {restoreResult && (
              <div className={`p-3 rounded-lg ${restoreResult.success ? 'bg-green-50 dark:bg-green-500/10 border border-green-300 dark:border-green-500/30' : 'bg-red-50 dark:bg-red-500/10 border border-red-300 dark:border-red-500/30'}`}>
                <div className="flex items-start gap-2 text-sm">
                  {restoreResult.success ? (
                    <CheckCircle className="w-4 h-4 text-green-600 dark:text-green-400 mt-0.5 flex-shrink-0" />
                  ) : (
                    <XCircle className="w-4 h-4 text-red-600 dark:text-red-400 mt-0.5 flex-shrink-0" />
                  )}
                  <div className={restoreResult.success ? 'text-green-800 dark:text-green-200' : 'text-red-800 dark:text-red-200'}>
                    {restoreResult.message}
                    {restoreResult.success && (
                      <div className="mt-2">
                        <Button
                          size="sm"
                          onClick={() => window.location.reload()}
                        >
                          <RotateCcw className="w-3 h-3" />
                          {t('backup.reloadNow')}
                        </Button>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}

            {/* Warning */}
            <div className="p-3 rounded-lg bg-yellow-50 dark:bg-yellow-500/10 border border-yellow-300 dark:border-yellow-500/30">
              <div className="flex items-start gap-2 text-sm">
                <AlertTriangle className="w-4 h-4 text-yellow-600 dark:text-yellow-400 mt-0.5 flex-shrink-0" />
                <div className="text-yellow-800 dark:text-yellow-200">
                  <span className="font-medium">{t('backup.restoreReplacesAll')}</span>{' '}
                  <span className="text-yellow-800/80 dark:text-yellow-200/70">{t('backup.restoreReplacesAllDetail')}</span>
                </div>
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Scheduled Local Backups (#884) */}
        <Card id="card-scheduled-backup">
          <CardHeader>
            <div className="flex items-center gap-2">
              <Clock className="w-5 h-5 text-bambu-green" />
              <h2 className="text-lg font-semibold text-white">{t('backup.scheduledLocalBackup.title')}</h2>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <p className="text-sm text-bambu-gray">{t('backup.scheduledLocalBackup.description')}</p>

            {/* Enable toggle */}
            <div className="flex items-center justify-between">
              <span className="text-sm text-white">{t('backup.scheduledLocalBackup.enabled')}</span>
              <Toggle
                checked={localBackupStatus?.enabled ?? false}
                disabled={!canUpdateSettings}
                onChange={async (checked) => {
                  try {
                    await api.updateSettings({ local_backup_enabled: checked });
                    refetchLocalStatus();
                    showToast(t('common.saved'), 'success');
                  } catch (e) {
                    showToast(e instanceof Error ? e.message : t('common.unknownError'), 'error');
                  }
                }}
              />
            </div>

            {localBackupStatus?.enabled && (
              <>
                {/* Schedule + time + retention + path */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <label className="text-sm">
                    <span className="block text-bambu-gray mb-1">{t('backup.scheduledLocalBackup.schedule')}</span>
                    <Select
                      className="w-full"
                      value={localBackupStatus?.schedule ?? 'daily'}
                      disabled={!canUpdateSettings}
                      onChange={async (e) => {
                        try {
                          await api.updateSettings({ local_backup_schedule: e.target.value });
                          refetchLocalStatus();
                        } catch (err) {
                          showToast(err instanceof Error ? err.message : t('common.unknownError'), 'error');
                        }
                      }}
                    >
                      <option value="hourly">{t('backup.scheduledLocalBackup.hourly')}</option>
                      <option value="daily">{t('backup.scheduledLocalBackup.daily')}</option>
                      <option value="weekly">{t('backup.scheduledLocalBackup.weekly')}</option>
                    </Select>
                  </label>

                  {(localBackupStatus?.schedule ?? 'daily') !== 'hourly' && (
                    <label className="text-sm">
                      <span className="block text-bambu-gray mb-1">{t('backup.scheduledLocalBackup.time')}</span>
                      <input
                        type="time"
                        value={localBackupStatus?.time ?? '03:00'}
                        disabled={!canUpdateSettings}
                        onChange={async (e) => {
                          try {
                            await api.updateSettings({ local_backup_time: e.target.value });
                            refetchLocalStatus();
                          } catch (err) {
                            showToast(err instanceof Error ? err.message : t('common.unknownError'), 'error');
                          }
                        }}
                        className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
                      />
                      <span className="block text-xs text-bambu-gray-light mt-1">
                        {t('backup.scheduledLocalBackup.localTimeHint', {
                          tz: localBackupStatus?.timezone || 'UTC',
                        })}
                      </span>
                    </label>
                  )}

                  <label className="text-sm">
                    <span className="block text-bambu-gray mb-1">{t('backup.scheduledLocalBackup.retention')}</span>
                    <NumberInput
                      min={1}
                      max={100}
                      integer
                      fallback={1}
                      value={localBackupStatus?.retention ?? 5}
                      disabled={!canUpdateSettings}
                      onCommit={async (v) => {
                        try {
                          await api.updateSettings({ local_backup_retention: v });
                          refetchLocalStatus();
                        } catch (err) {
                          showToast(err instanceof Error ? err.message : t('common.unknownError'), 'error');
                        }
                      }}
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
                    />
                  </label>

                  <label className="text-sm sm:col-span-2">
                    <span className="block text-bambu-gray mb-1">{t('backup.scheduledLocalBackup.path')}</span>
                    <input
                      type="text"
                      value={localBackupPath}
                      placeholder={localBackupStatus?.default_path ?? ''}
                      disabled={!canUpdateSettings}
                      onChange={(e) => setLocalBackupPath(e.target.value)}
                      onBlur={async () => {
                        if (localBackupPath === (localBackupStatus?.path ?? '')) return;
                        try {
                          await api.updateSettings({ local_backup_path: localBackupPath });
                          refetchLocalStatus();
                          refetchLocalBackups();
                          refetchLocalPathCheck();
                        } catch (err) {
                          showToast(err instanceof Error ? err.message : t('common.unknownError'), 'error');
                        }
                      }}
                      className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
                    />
                    <p className="text-xs text-bambu-gray/70 mt-1">{t('backup.scheduledLocalBackup.pathHint')}</p>
                  </label>

                  {/* Path diagnosis (#2544). Outside the <label> above on purpose:
                      <div>/<pre> aren't valid label content, and clicking the
                      remedy snippet to copy it would otherwise focus the input. */}
                  {localBackupPathCheck && !localBackupPathCheck.writable && (
                    <div className="sm:col-span-2 rounded-lg border border-red-500/30 bg-red-500/10 p-3">
                      <div className="flex items-start gap-2">
                        <AlertTriangle className="w-4 h-4 text-red-400 flex-shrink-0 mt-0.5" />
                        <div className="min-w-0">
                          <div className="text-sm font-medium text-red-300">
                            {t('backup.pathCheck.title', { path: localBackupPathCheck.path })}
                          </div>
                          <p className="text-xs text-bambu-gray mt-1">
                            {t(`backup.pathCheck.${localBackupPathCheck.code}`, {
                              path: localBackupPathCheck.path,
                              defaultValue: localBackupPathCheck.message,
                            })}
                          </p>
                          {localBackupPathCheck.remedy && (
                            <>
                              <div className="text-[11px] uppercase tracking-wider text-bambu-gray/70 mt-2">
                                {t('backup.pathCheck.howToFix')}
                              </div>
                              <pre className="mt-1 overflow-x-auto rounded bg-bambu-dark p-2 text-[11px] text-bambu-gray whitespace-pre-wrap">
                                {localBackupPathCheck.remedy}
                              </pre>
                            </>
                          )}
                          {localBackupPathCheck.detail && (
                            <p className="mt-2 text-xs text-bambu-gray/70 break-words">{localBackupPathCheck.detail}</p>
                          )}
                        </div>
                      </div>
                    </div>
                  )}

                  {localBackupPathCheck?.writable && localBackupPathCheck.warning === 'container_ephemeral' && (
                    <div className="sm:col-span-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3">
                      <div className="flex items-start gap-2">
                        <AlertTriangle className="w-4 h-4 text-amber-400 flex-shrink-0 mt-0.5" />
                        <div className="min-w-0">
                          <div className="text-sm font-medium text-amber-300">
                            {t('backup.pathCheck.ephemeralTitle')}
                          </div>
                          <p className="text-xs text-bambu-gray mt-1">
                            {t('backup.pathCheck.container_ephemeral', { path: localBackupPathCheck.path })}
                          </p>
                          {localBackupPathCheck.remedy && (
                            <>
                              <div className="text-[11px] uppercase tracking-wider text-bambu-gray/70 mt-2">
                                {t('backup.pathCheck.howToFix')}
                              </div>
                              <pre className="mt-1 overflow-x-auto rounded bg-bambu-dark p-2 text-[11px] text-bambu-gray whitespace-pre-wrap">
                                {localBackupPathCheck.remedy}
                              </pre>
                            </>
                          )}
                        </div>
                      </div>
                    </div>
                  )}
                </div>

                {/* Status row */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm bg-bambu-dark/50 rounded-lg p-3">
                  <div>
                    <div className="text-bambu-gray text-xs">{t('backup.scheduledLocalBackup.lastRun')}</div>
                    <div className="text-white">
                      {formatDateTime(localBackupStatus?.last_backup_at ?? null, timeFormat, dateFormat)}
                      {localBackupStatus?.last_status && (
                        <span className={`ml-2 text-xs ${localBackupStatus.last_status === 'success' ? 'text-status-ok' : 'text-status-error'}`}>
                          ({t(`backup.scheduledLocalBackup.lastStatus.${localBackupStatus.last_status}`)})
                        </span>
                      )}
                    </div>
                    {/* The reason, not just the word "(failed)". Covers every
                        failure, including the ones the path probe can't
                        predict — mid-run ENOSPC, a DB lock (#2544). */}
                    {localBackupStatus?.last_status === 'failed' && localBackupStatus.last_message && (
                      <p className="text-xs text-status-error/80 mt-1 break-words">
                        {localBackupFailureText(t, localBackupStatus.last_failure, localBackupStatus.last_message)}
                      </p>
                    )}
                    {localBackupStatus?.last_status === 'failed' && localBackupStatus.last_failure?.path && localBackupStatus.last_failure.code !== 'error' && (
                      <p className="text-xs text-status-error/60 mt-1 break-words">{localBackupStatus.last_failure.detail}</p>
                    )}
                  </div>
                  <div>
                    <div className="text-bambu-gray text-xs">{t('backup.scheduledLocalBackup.nextRun')}</div>
                    <div className="text-white">{formatDateTime(localBackupStatus?.next_run ?? null, timeFormat, dateFormat)}</div>
                  </div>
                </div>
              </>
            )}

            {/* Run-now button */}
            <Button
              variant="secondary"
              disabled={!canCreateBackup || localBackupStatus?.is_running || isExporting || isRestoring}
              onClick={async () => {
                try {
                  const result = await api.triggerLocalBackup();
                  if (result.success) {
                    showToast(t('backup.scheduledLocalBackup.runSuccess', { filename: result.filename ?? '' }), 'success');
                  } else if (result.busy) {
                    showToast(t('backup.scheduledLocalBackup.busy'), 'warning');
                  } else {
                    showToast(localBackupFailureText(t, result.failure, result.message, true), 'error');
                  }
                  refetchLocalStatus();
                  refetchLocalBackups();
                } catch (e) {
                  showToast(e instanceof Error ? e.message : t('common.unknownError'), 'error');
                }
              }}
            >
              {localBackupStatus?.is_running ? (
                <Loader2 className="w-4 h-4 animate-spin mr-2" />
              ) : (
                <Play className="w-4 h-4 mr-2" />
              )}
              {t('backup.scheduledLocalBackup.runNow')}
            </Button>

            {/* Backups list */}
            <div>
              <h3 className="text-sm text-bambu-gray mb-2">{t('backup.scheduledLocalBackup.backups')}</h3>
              {!localBackups || localBackups.length === 0 ? (
                <p className="text-bambu-gray/60 text-sm italic">{t('backup.scheduledLocalBackup.noBackups')}</p>
              ) : (
                <div className="space-y-1">
                  {localBackups.map((b) => (
                    <div key={b.filename} className="flex items-center gap-3 p-2 bg-bambu-dark/50 rounded-lg">
                      <Database className="w-4 h-4 text-bambu-gray shrink-0" />
                      <div className="flex-1 min-w-0">
                        <p className="text-sm text-white truncate">{b.filename}</p>
                        <p className="text-xs text-bambu-gray">
                          {(b.size / (1024 * 1024)).toFixed(1)} MB · {formatDateTime(b.created_at, timeFormat, dateFormat)}
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => void handleLocalBackupDownload(b.filename)}
                        aria-label={t('backup.scheduledLocalBackup.download')} data-hint={t('backup.scheduledLocalBackup.download')}
                        className="p-1.5 rounded hover:bg-bambu-green/20 text-bambu-green transition-colors"
                      >
                        <Download className="w-4 h-4" />
                      </button>
                      {canRestoreBackup && <button
                        type="button"
                        onClick={() => setScheduledRestoreFile(b.filename)}
                        aria-label={t('backup.scheduledLocalBackup.restore')} data-hint={t('backup.scheduledLocalBackup.restore')}
                        className="p-1.5 rounded hover:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400 transition-colors"
                      >
                        <RotateCcw className="w-4 h-4" />
                      </button>}
                      {canCreateBackup && <button
                        type="button"
                        onClick={() => setScheduledDeleteFile(b.filename)}
                        aria-label={t('backup.scheduledLocalBackup.delete')} data-hint={t('backup.scheduledLocalBackup.delete')}
                        className="p-1.5 rounded hover:bg-red-500/20 text-red-700 dark:text-red-400 transition-colors"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Scheduled-backup restore confirmation */}
      {scheduledRestoreFile && (
        <ConfirmModal
          title={t('backup.restoreConfirmTitle')}
          message={`${t('backup.restoreConfirmMessage', { filename: scheduledRestoreFile })}\n\n${t('backup.restoreFromGit.vpDrainWarning')}`}
          confirmText={t('backup.restoreConfirmButton')}
          variant="danger"
          onConfirm={async () => {
            const filename = scheduledRestoreFile;
            setScheduledRestoreFile(null);
            await runZipRestore(filename);
          }}
          onCancel={() => setScheduledRestoreFile(null)}
        />
      )}

      {/* Scheduled-backup delete confirmation */}
      {scheduledDeleteFile && (
        <ConfirmModal
          title={t('backup.scheduledLocalBackup.deleteConfirmTitle')}
          message={t('backup.scheduledLocalBackup.deleteConfirmMessage', { filename: scheduledDeleteFile })}
          confirmText={t('common.delete')}
          variant="danger"
          onConfirm={async () => {
            const filename = scheduledDeleteFile;
            setScheduledDeleteFile(null);
            try {
              // A refusal is an error the server words in the system language.
              await api.deleteLocalBackup(filename);
              showToast(t('backup.scheduledLocalBackup.deleted'), 'success');
              refetchLocalBackups();
            } catch (e) {
              showToast(e instanceof Error ? e.message : t('common.unknownError'), 'error');
            }
          }}
          onCancel={() => setScheduledDeleteFile(null)}
        />
      )}

      {/* Restore Confirmation Modal */}
      {showRestoreConfirm && restoreFile && (
        <ConfirmModal
          title={t('backup.restoreConfirmTitle')}
          message={`${t('backup.restoreConfirmMessage', { filename: restoreFile.name })}\n\n${t('backup.restoreFromGit.vpDrainWarning')}`}
          confirmText={t('backup.restoreConfirmButton')}
          variant="danger"
          onConfirm={async () => {
            setShowRestoreConfirm(false);
            await runZipRestore(restoreFile);
          }}
          onCancel={() => {
            setShowRestoreConfirm(false);
            setRestoreFile(null);
          }}
        />
      )}

      {calibrationConfirmation && (
        <ConfirmModal
          title={t('backup.calibrationResidualTitle')}
          message={`${calibrationConfirmation.message}\n\n${t('backup.calibrationResidualCount', { count: calibrationConfirmation.count })}`}
          confirmText={t('backup.calibrationResidualAccept')}
          variant="danger"
          onConfirm={async () => {
            const confirmation = calibrationConfirmation;
            setCalibrationConfirmation(null);
            await runZipRestore(confirmation.source, confirmation.receipt);
          }}
          onCancel={() => setCalibrationConfirmation(null)}
        />
      )}

      {/* Blocking overlay during backup/restore operations */}
      {(isExporting || isRestoring) && (
        // not-a-modal: loading
        <div className="fixed inset-0 bg-black/50 backdrop-blur-sm flex items-center justify-center z-[49]">
          <div className="bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-xl p-8 max-w-md w-full mx-4 text-center">
            <div className="flex justify-center mb-4">
              <div className="relative">
                <div className="w-16 h-16 border-4 border-bambu-dark-tertiary rounded-full"></div>
                <div className="w-16 h-16 border-4 border-bambu-green border-t-transparent rounded-full absolute inset-0 animate-spin"></div>
              </div>
            </div>
            <h3 className="text-xl font-semibold text-white mb-2">
              {isExporting ? t('backup.creatingBackup') : t('backup.restoringBackup')}
            </h3>
            <p className="text-bambu-gray mb-4">
              {operationStatus || (isExporting ? t('backup.preparing') : t('backup.processing'))}
            </p>
            <div className="p-3 rounded-lg bg-yellow-50 dark:bg-yellow-500/10 border border-yellow-300 dark:border-yellow-500/30">
              <div className="flex items-start gap-2 text-sm">
                <AlertTriangle className="w-4 h-4 text-yellow-600 dark:text-yellow-400 mt-0.5 flex-shrink-0" />
                <p className="text-yellow-800 dark:text-yellow-200 text-left">
                  {t('backup.doNotClosePage')}
                </p>
              </div>
            </div>
          </div>
        </div>
      )}

      {showGitRestore && <GitRestoreModal onClose={() => setShowGitRestore(false)} />}
    </div>
  );
}
