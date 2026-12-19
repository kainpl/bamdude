import { useEffect, useMemo, useState } from 'react';
import { useLocation } from 'react-router';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  Server,
  Database,
  Radio,
  Activity,
  HardDrive,
  Cpu,
  MemoryStick,
  Printer,
  Archive,
  Clock,
  CheckCircle2,
  XCircle,
  Loader2,
  RefreshCw,
  Plug,
  FolderKanban,
  Palette,
  Bug,
  Download,
  Headphones,
  FolderOpen,
  Cog,
  Info,
  Stethoscope,
  HeartPulse,
} from 'lucide-react';
import { api, supportApi, type Printer as PrinterModel } from '../api/client';
import { Card } from '../components/Card';
import { LogViewer } from '../components/LogViewer';
import { DownloadJobPanel } from '../components/downloads/DownloadJobPanel';
import { isTerminal, useDownloadJob, type DownloadJobApi } from '../components/downloads/useDownloadJob';
import { LoadingBlock } from '../components/LoadingBlock';
import { ConnectionDiagnosticModal } from '../components/ConnectionDiagnostic';
import { SystemHealthPanel } from '../components/SystemHealthPanel';
import { PrintStateIssuesPanel } from '../components/PrintStateIssuesPanel';
import { QueueLeftoversPanel } from '../components/QueueLeftoversPanel';
import { LogArchivesPanel } from '../components/LogArchivesPanel';
import { SlicerHealthIndicator } from '../components/SlicerHealthIndicator';
import { StepPreviewComponentRow } from '../components/StepPreviewComponentRow';
import { formatDateTime, type TimeFormat } from '../utils/date';

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function StatCard({
  icon: Icon,
  label,
  value,
  subValue,
  color = 'text-bambu-green',
}: {
  icon: React.ElementType;
  label: string;
  value: string | number;
  subValue?: string;
  color?: string;
}) {
  return (
    <div className="flex items-start gap-3 p-4 bg-bambu-dark rounded-lg">
      <div className={`p-2 rounded-lg bg-bambu-dark-tertiary ${color}`}>
        <Icon className="w-5 h-5" />
      </div>
      <div className="flex-1 min-w-0">
        <p className="text-sm text-bambu-gray">{label}</p>
        <p className="text-lg font-semibold text-white truncate">{value}</p>
        {subValue && <p className="text-xs text-bambu-gray mt-0.5">{subValue}</p>}
      </div>
    </div>
  );
}

function ProgressBar({ percent, color = 'bg-bambu-green' }: { percent: number; color?: string }) {
  return (
    <div className="w-full h-2 bg-bambu-dark rounded-full overflow-hidden">
      <div
        className={`h-full ${color} transition-all duration-300`}
        style={{ width: `${Math.min(100, percent)}%` }}
      />
    </div>
  );
}

function Section({
  title,
  icon: Icon,
  children,
}: {
  title: string;
  icon: React.ElementType;
  children: React.ReactNode;
}) {
  return (
    <Card className="p-4">
      <div className="flex items-center gap-2 mb-4">
        <Icon className="w-5 h-5 text-bambu-green" />
        <h2 className="text-lg font-semibold text-white">{title}</h2>
      </div>
      {children}
    </Card>
  );
}

export function SystemInfoPage() {
  const { t, i18n } = useTranslation();
  const location = useLocation();

  // Diagnostics, not configuration: when readings look wrong the first two
  // questions are which dongle is answering and on which network, and both were
  // unreachable outside the settings tab.
  const { data: zigbeeStatus } = useQuery({ queryKey: ['zigbee-status'], queryFn: api.getZigbeeStatus });
  const { data: zigbeeDevices } = useQuery({ queryKey: ['zigbee-devices'], queryFn: api.getZigbeeDevices });
  const queryClient = useQueryClient();
  const [bundleError, setBundleError] = useState<string | null>(null);
  const [bundleStarting, setBundleStarting] = useState(false);
  const [debugToggling, setDebugToggling] = useState(false);
  const [diagnosticPrinter, setDiagnosticPrinter] = useState<PrinterModel | null>(null);

  const { data: systemInfo, isLoading, refetch, isFetching } = useQuery({
    queryKey: ['systemInfo'],
    queryFn: api.getSystemInfo,
    refetchInterval: 30000, // Auto-refresh every 30 seconds
  });

  // ⚠️ Slower cadence than /system/info on purpose: this one is dialect-branched
  // and heavier, and its numbers do not move between two 30-second ticks.
  const { data: dbHealth } = useQuery({
    queryKey: ['system-database'],
    queryFn: api.getDatabaseHealth,
    refetchInterval: 60000,
  });

  const { data: debugLoggingState } = useQuery({
    queryKey: ['debugLogging'],
    queryFn: supportApi.getDebugLoggingState,
    staleTime: 10 * 1000, // 10 seconds
    refetchInterval: 10 * 1000,
  });

  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
  });

  const { data: libraryStats } = useQuery({
    queryKey: ['library-stats'],
    queryFn: api.getLibraryStats,
  });

  const { data: allPrinters } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  const {
    data: systemHealth,
    refetch: refetchHealth,
    isFetching: healthFetching,
  } = useQuery({
    queryKey: ['systemHealth'],
    queryFn: api.getSystemHealth,
    staleTime: 60 * 1000,
  });

  const timeFormat: TimeFormat = settings?.time_format || 'system';

  const handleToggleDebugLogging = async () => {
    setDebugToggling(true);
    try {
      const newState = await supportApi.setDebugLogging(!debugLoggingState?.enabled);
      // Immediately update the cache with the new state (includes fresh enabled_at timestamp)
      queryClient.setQueryData(['debugLogging'], newState);
    } catch (err) {
      console.error('Failed to toggle debug logging:', err);
    } finally {
      setDebugToggling(false);
    }
  };

  // Printers whose MQTT recording the operator ticked. Empty by default: those
  // files are the only raw thing this ZIP can carry.
  const [selectedMqttPrinters, setSelectedMqttPrinters] = useState<number[]>([]);
  const { data: printersForMqtt = [] } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });
  // Read from the printer row: it carries the persisted intent, which is the
  // right question here — "what did the operator switch on" — and saves a
  // status round-trip per printer.
  const recordingPrinters = printersForMqtt.filter((p) => p.mqtt_recording);

  // The bundle is built by a download job on the server: a day of DEBUG log can
  // take minutes to pack, longer than a reverse proxy keeps one request open.
  // The page follows the job and saves the ready ZIP through the browser's own
  // download; the file never passes through JavaScript.
  const bundleApi = useMemo<DownloadJobApi>(
    () => ({
      get: supportApi.getSupportBundleJob,
      cancel: supportApi.cancelSupportBundleJob,
      mint: supportApi.mintSupportBundleUrl,
    }),
    [],
  );
  const bundleJob = useDownloadJob(bundleApi);
  const adoptBundle = bundleJob.adopt;
  // A bundle started before the page was left is found again — shown, never saved by itself.
  useEffect(() => {
    let ignore = false;
    supportApi
      .listSupportBundleJobs()
      .then(({ jobs }) => {
        if (ignore) return;
        const current = [...jobs]
          .reverse()
          .find((job) => job.phase === 'queued' || job.phase === 'preparing' || job.phase === 'cancelling' || job.phase === 'ready');
        if (current) adoptBundle(current);
      })
      .catch(() => {
        // Nothing to pick up.
      });
    return () => {
      ignore = true;
    };
  }, [adoptBundle]);
  const bundleBuilding = bundleStarting || (bundleJob.job !== null && !bundleJob.lost && !isTerminal(bundleJob.job));

  const handleDownloadBundle = async () => {
    setBundleError(null);
    setBundleStarting(true);
    try {
      const created = await supportApi.createSupportBundleJob(selectedMqttPrinters);
      bundleJob.adopt(created, { autoSave: true });
    } catch (err) {
      setBundleError(err instanceof Error ? err.message : t('support.bundleStartFailed'));
    } finally {
      setBundleStarting(false);
    }
  };

  const dismissBundle = () => {
    const job = bundleJob.job;
    if (job && job.phase === 'ready' && !bundleJob.lost) {
      void supportApi.cancelSupportBundleJob(job.job_id).catch(() => {});
    }
    bundleJob.adopt(null);
  };

  // ⚠️ The title and the Refresh button are drawn before the numbers arrive,
  // not after. Both branches below used to replace the whole page — one with a
  // spinner, one with a sentence — so a slow or failing query left nothing on
  // screen to tell you which page you were even on, and nothing to press to try
  // again. Only the sections wait.
  // Header. Same stacking as the Spool Inventory header — fewer buttons, so it
  // only just overflows at 390px, but the overflow is the same. `items-start`
  // keeps the action at its own width while stacked instead of stretching it
  // across the page.
  const pageHeader = (
      <div className="flex flex-col items-start gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white flex items-center gap-3"><Info className="w-6 h-6 text-bambu-green" />{t('system.title', 'System Information')}</h1>
          <p className="text-sm text-bambu-gray">{t('system.subtitle', 'Monitor system resources and database statistics')}</p>
        </div>

        <button
          onClick={() => refetch()}
          disabled={isFetching}
          className="flex items-center gap-2 px-4 py-2 bg-bambu-dark-secondary hover:bg-bambu-dark-tertiary rounded-lg transition-colors disabled:opacity-50"
        >
          <RefreshCw className={`w-4 h-4 ${isFetching ? 'animate-spin' : ''}`} />
          {t('common.refresh', 'Refresh')}
        </button>
      </div>
  );

  if (isLoading || !systemInfo) {
    return (
      <div className="p-4 space-y-4">
        {pageHeader}
        {isLoading ? (
          <LoadingBlock label={t('common.loading')} className="h-64 text-bambu-gray" />
        ) : (
          <div className="p-4 text-center text-bambu-gray">
            {t('system.failedToLoad', 'Failed to load system information')}
          </div>
        )}
      </div>
    );
  }

  const diskColor =
    systemInfo.storage.disk_percent_used > 90
      ? 'bg-red-500'
      : systemInfo.storage.disk_percent_used > 75
      ? 'bg-yellow-500'
      : 'bg-bambu-green';

  const memoryColor =
    systemInfo.memory.percent_used > 90
      ? 'bg-red-500'
      : systemInfo.memory.percent_used > 75
      ? 'bg-yellow-500'
      : 'bg-bambu-green';

  return (
    <div className="p-4 space-y-4">
      {pageHeader}

      {/* Application Info */}
      <Section title={t('system.application', 'Application')} icon={Server}>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <StatCard
            icon={Server}
            label={t('system.version', 'Version')}
            value={`v${systemInfo.app.version}`}
          />
          <StatCard
            icon={Clock}
            label={t('system.bamdudeUptime', 'BamDude Uptime')}
            value={systemInfo.app.uptime_formatted || '-'}
          />
          <StatCard
            icon={Clock}
            label={t('system.bamdudeStarted', 'BamDude Started')}
            value={systemInfo.app.started_at ? formatDateTime(systemInfo.app.started_at, timeFormat) : '-'}
          />
        </div>
      </Section>

      {/* Slicer Sidecars — live reachability of OrcaSlicer / BambuStudio
          HTTP sidecars. Always rendered so a user toggling the feature
          off doesn't wonder why a section disappeared; if disabled in
          Settings, surface a one-liner instead of cards. Each card
          auto-refreshes every 30 s, mirroring this page's main poll. */}
      <Section title={t('slicerHealth.sectionTitle', 'Slicer Sidecars')} icon={Cog}>
        <p className="text-sm text-bambu-gray mb-4">
          {t(
            'slicerHealth.sectionDescription',
            'Live status of the OrcaSlicer / BambuStudio HTTP sidecars BamDude calls for server-side slicing. Configure URLs in Settings → Profiles → Slicer API.',
          )}
        </p>
        {settings?.use_slicer_api ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <SlicerHealthIndicator slicer="orcaslicer" variant="card" pollMs={30000} />
            <SlicerHealthIndicator slicer="bambu_studio" variant="card" pollMs={30000} />
          </div>
        ) : (
          <p className="text-sm text-amber-800 dark:text-amber-200 bg-amber-900/20 border border-amber-700/40 rounded p-3">
            {t(
              'slicerHealth.notEnabled',
              'Server-side slicing is disabled in Settings → Profiles → Slicer API.',
            )}
          </p>
        )}
      </Section>

      {/* Support & Troubleshooting */}
      <Section title={t('support.title', 'Support & Troubleshooting')} icon={Headphones}>
        <div className="space-y-4">
          <p className="text-sm text-bambu-gray">
            {t('support.description', 'Enable debug logging to capture detailed information, then download a support bundle to share when reporting issues.')}
          </p>

          {/* Debug Logging Toggle */}
          <div className="flex items-center justify-between p-4 bg-bambu-dark rounded-lg">
            <div className="flex items-center gap-3">
              <div className={`p-2 rounded-lg ${debugLoggingState?.enabled ? 'bg-amber-500/20 text-amber-500' : 'bg-bambu-dark-tertiary text-bambu-gray'}`}>
                <Bug className="w-5 h-5" />
              </div>
              <div>
                <p className="font-medium text-white">{t('support.debugLogging', 'Debug Logging')}</p>
                <p className="text-sm text-bambu-gray">
                  {debugLoggingState?.enabled
                    ? t('support.debugLoggingEnabled', 'Capturing detailed logs')
                    : t('support.debugLoggingDisabled', 'Normal logging level')}
                  {debugLoggingState?.enabled && debugLoggingState.duration_seconds !== null && (
                    <span className="text-amber-700 dark:text-amber-400 ml-2">
                      ({Math.floor(debugLoggingState.duration_seconds / 60)}m {debugLoggingState.duration_seconds % 60}s)
                    </span>
                  )}
                </p>
              </div>
            </div>
            <button
              onClick={handleToggleDebugLogging}
              disabled={debugToggling}
              className={`px-4 py-2 rounded-lg font-medium transition-colors flex items-center gap-2 ${
                debugLoggingState?.enabled
                  ? 'bg-amber-100 text-amber-700 hover:bg-amber-200 dark:bg-amber-500/20 dark:text-amber-400 dark:hover:bg-amber-500/30'
                  : 'bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30'
              } disabled:opacity-50`}
            >
              {debugToggling && <Loader2 className="w-4 h-4 animate-spin" />}
              {debugLoggingState?.enabled
                ? t('support.disableDebug', 'Disable')
                : t('support.enableDebug', 'Enable')}
            </button>
          </div>

          {/* Support Bundle Download */}
          <div className="flex items-center justify-between p-4 bg-bambu-dark rounded-lg">
            <div className="flex items-center gap-3">
              <div className="p-2 rounded-lg bg-bambu-dark-tertiary text-bambu-green">
                <Download className="w-5 h-5" />
              </div>
              <div>
                <p className="font-medium text-white">{t('support.supportBundle', 'Support Bundle')}</p>
                <p className="text-sm text-bambu-gray">
                  {t('support.supportBundleDescription', 'Download system info and logs as a ZIP file')}
                </p>
              </div>
            </div>
            <button
              onClick={handleDownloadBundle}
              disabled={bundleBuilding || !debugLoggingState?.enabled}
              className="px-4 py-2 rounded-lg font-medium bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30 transition-colors flex items-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
              data-hint={!debugLoggingState?.enabled ? t('support.enableDebugFirst', 'Enable debug logging first') : undefined}
            >
              {bundleBuilding && <Loader2 className="w-4 h-4 animate-spin" />}
              {bundleBuilding
                ? t('support.bundleGenerating', 'Generating...')
                : t('common.download', 'Download')}
            </button>
          </div>

          {/* MQTT recordings, opt-in per printer.
              ⚠️ The label names what it adds. Everything else in this ZIP is
              sanitised — no names, serials or IPs — and the text posted to
              GitHub says so; a raw capture carries the serial in the topic and
              LAN addresses in net.info. Somebody attaching this to a public
              issue should know that before they tick it, not after. */}
          {recordingPrinters.length > 0 && (
            <div className="mt-4 pt-4 border-t border-bambu-dark-tertiary space-y-2">
              <p className="text-sm text-bambu-gray">{t('support.mqttRecordingsAvailable')}</p>
              {recordingPrinters.map((printer) => (
                <label key={printer.id} className="flex items-start gap-2 text-sm text-white cursor-pointer">
                  <input
                    type="checkbox"
                    className="accent-bambu-green mt-0.5"
                    checked={selectedMqttPrinters.includes(printer.id)}
                    onChange={(e) =>
                      setSelectedMqttPrinters((prev) =>
                        e.target.checked ? [...prev, printer.id] : prev.filter((id) => id !== printer.id),
                      )
                    }
                  />
                  <span>{t('support.includeMqttRecording', { name: printer.name })}</span>
                </label>
              ))}
            </div>
          )}

          {/* The job: its phase, Cancel while it builds, Save once it is ready. */}
          {bundleJob.job && (
            <DownloadJobPanel
              job={bundleJob.job}
              lost={bundleJob.lost}
              saving={bundleJob.saving}
              saveError={bundleJob.saveError}
              onCancel={() => void bundleJob.cancel()}
              onSave={(acceptPartial) => void bundleJob.save(acceptPartial)}
              onDismiss={dismissBundle}
              className=""
              failedMessage={bundleJob.job.error === 'nothing_downloaded' ? t('support.bundleNotBuilt') : null}
            />
          )}

          {/* Progress indicator — bundle generation now runs connection +
              virtual-printer diagnostics and the log-health scan before
              writing the ZIP (#1506 follow-up), so the wait is longer than
              a pure file-export. List what's running so it's not opaque. */}
          {bundleBuilding && (
            <div className="p-3 bg-bambu-dark-tertiary/40 rounded-lg space-y-1">
              <p className="text-sm font-medium text-white flex items-center gap-2">
                <Loader2 className="w-3.5 h-3.5 animate-spin text-bambu-green" />
                {t('support.bundleGenerating', 'Generating...')}
              </p>
              <ul className="text-xs text-bambu-gray list-disc list-inside space-y-0.5 pl-1">
                <li>{t('support.bundleStepConnection', 'Running printer connectivity checks')}</li>
                <li>{t('support.bundleStepVirtualPrinters', 'Running virtual-printer setup checks')}</li>
                <li>{t('support.bundleStepLogScan', 'Scanning recent logs for known issues')}</li>
                <li>{t('support.bundleStepBuild', 'Building the support bundle ZIP')}</li>
              </ul>
            </div>
          )}

          {/* Error message */}
          {bundleError && (
            <div className="p-3 bg-red-100 border border-red-300 rounded-lg text-red-700 dark:bg-red-500/20 dark:border-red-500/30 dark:text-red-400 text-sm">
              {bundleError}
            </div>
          )}

          {/* Instructions */}
          {!debugLoggingState?.enabled && (
            <div className="p-4 bg-bambu-dark-tertiary/50 rounded-lg">
              <p className="text-sm text-bambu-gray">
                <span className="text-amber-700 dark:text-amber-400 font-medium">{t('support.instructions', 'To report an issue:')}</span>
                <br />
                1. {t('support.step1', 'Enable debug logging')}
                <br />
                2. {t('support.step2', 'Reproduce the issue')}
                <br />
                3. {t('support.step3', 'Download the support bundle')}
                <br />
                4. {t('support.step4', 'Attach the ZIP file to your issue report')}
              </p>
            </div>
          )}

          {/* Privacy Info */}
          <div className="p-4 bg-bambu-dark rounded-lg space-y-3">
            <p className="text-sm font-medium text-white">{t('support.privacyTitle', 'What\'s in the support bundle?')}</p>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-sm">
              <div>
                <p className="text-bambu-green font-medium mb-1">{t('support.collected', 'Collected:')}</p>
                <ul className="text-bambu-gray space-y-0.5">
                  <li>• {t('support.collectItem1', 'App version and debug mode')}</li>
                  <li>• {t('support.collectItem2', 'OS, architecture, Python version')}</li>
                  <li>• {t('support.collectItem3', 'Database statistics (counts only)')}</li>
                  <li>• {t('support.collectItem4', 'Printer models and nozzle counts')}</li>
                  <li>• {t('support.collectItem5', 'Non-sensitive settings (themes, formats)')}</li>
                  <li>• {t('support.collectItem6', 'Debug logs (sanitized)')}</li>
                  <li>• {t('support.collectItem7', 'Printer connectivity and firmware versions')}</li>
                  <li>• {t('support.collectItem8', 'Integration status (Spoolman, MQTT, HA)')}</li>
                  <li>• {t('support.collectItem9', 'Network interfaces (subnets only)')}</li>
                  <li>• {t('support.collectItem10', 'Python package versions')}</li>
                  <li>• {t('support.collectItem11', 'Database health checks')}</li>
                  <li>• {t('support.collectItem12', 'Docker environment details')}</li>
                </ul>
              </div>
              <div>
                <p className="text-red-700 dark:text-red-400 font-medium mb-1">{t('support.notCollected', 'NOT collected:')}</p>
                <ul className="text-bambu-gray space-y-0.5">
                  <li>• {t('support.notItem1', 'Printer names and serial numbers')}</li>
                  <li>• {t('support.notItem2', 'Access codes and passwords')}</li>
                  <li>• {t('support.notItem3', 'Email addresses')}</li>
                  <li>• {t('support.notItem4', 'API keys and tokens')}</li>
                  <li>• {t('support.notItem5', 'Webhook URLs')}</li>
                  <li>• {t('support.notItem6', 'Your hostname or username')}</li>
                  <li>• {t('support.notItem7', 'IP addresses')}</li>
                </ul>
              </div>
            </div>
            <p className="text-xs text-bambu-gray/70">
              {t('support.privacyNote', 'Email addresses in logs are replaced with [EMAIL], printer names with [PRINTER], serial numbers with [SERIAL], and IP addresses with [IP].')}
            </p>
          </div>

          {/* Log Viewer — live tail of bamdude.log */}
          <LogViewer />

          {/* Historical archives — daily-rotated bamdude-YYYY-MM-DD.log files */}
          <PrintStateIssuesPanel key={location.search} search={location.search} />
          <QueueLeftoversPanel />
          <LogArchivesPanel />
        </div>
      </Section>

      {/* Connection Diagnostic */}
      <Section title={t('diagnostic.sectionTitle', 'Connection Diagnostic')} icon={Stethoscope}>
        <p className="text-sm text-bambu-gray mb-4">
          {t(
            'diagnostic.sectionDescription',
            "Check why a printer won't connect or won't print – port reachability, LAN developer mode, Docker network mode, and credentials.",
          )}
        </p>
        {allPrinters && allPrinters.length > 0 ? (
          <div className="space-y-2">
            {allPrinters.map((printer) => (
              <div
                key={printer.id}
                className="flex items-center justify-between p-3 bg-bambu-dark rounded-lg"
              >
                <div className="min-w-0">
                  <span className="font-medium text-white">{printer.name}</span>
                  <span className="text-sm text-bambu-gray ml-2">{printer.ip_address}</span>
                </div>
                <button
                  onClick={() => setDiagnosticPrinter(printer)}
                  className="flex items-center gap-2 px-3 py-1.5 text-sm bg-bambu-dark-secondary hover:bg-bambu-dark-tertiary text-white rounded-lg transition-colors flex-shrink-0"
                >
                  <Stethoscope className="w-4 h-4" />
                  {t('diagnostic.runButton', 'Run diagnostic')}
                </button>
              </div>
            ))}
          </div>
        ) : (
          <p className="text-bambu-gray">{t('diagnostic.noPrinters', 'No printers configured.')}</p>
        )}
      </Section>

      {/* System Health */}
      <Section title={t('systemHealth.sectionTitle')} icon={HeartPulse}>
        <div className="flex items-start justify-between gap-3 mb-3">
          <p className="text-sm text-bambu-gray">{t('systemHealth.sectionDescription')}</p>
          <button
            onClick={() => refetchHealth()}
            disabled={healthFetching}
            className="flex items-center gap-2 px-3 py-1.5 text-sm bg-bambu-dark-secondary hover:bg-bambu-dark-tertiary text-white rounded-lg transition-colors flex-shrink-0 disabled:opacity-50"
          >
            <RefreshCw className={`w-4 h-4 ${healthFetching ? 'animate-spin' : ''}`} />
            {t('systemHealth.rescan')}
          </button>
        </div>
        {systemHealth ? (
          <SystemHealthPanel result={systemHealth} showPrintState />
        ) : (
          <LoadingBlock label={t('common.loading')} className="py-4 text-bambu-gray" />
        )}
      </Section>

      {/* Database Stats */}
      {/* Rendered only when Zigbee is actually in use. A diagnostics page should
          not carry a permanent entry about a feature the install has switched
          off — that is noise, and noise is what gets skimmed past. */}
      {zigbeeStatus && zigbeeStatus.state !== 'disabled' && (
        <Section title={t('system.zigbeeCoordinator', 'Zigbee Coordinator')} icon={Radio}>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <StatCard
              icon={Radio}
              label={t('system.zigbeeState', 'State')}
              value={t(`settings.zigbee.state.${zigbeeStatus.state}`)}
              /* Verbatim: the reason is the only part that says what to do. */
              subValue={zigbeeStatus.reason || undefined}
            />
            <StatCard
              icon={Plug}
              label={t('system.zigbeePairedDevices', 'Paired Devices')}
              value={(zigbeeDevices?.devices ?? []).length}
            />
            {zigbeeStatus.coordinator && (
              <>
                <StatCard
                  icon={Radio}
                  label={t('system.zigbeeRadio', 'Radio')}
                  value={
                    [zigbeeStatus.coordinator.manufacturer, zigbeeStatus.coordinator.model]
                      .filter(Boolean)
                      .join(' ') || '–'
                  }
                  subValue={zigbeeStatus.coordinator.version ? `v${zigbeeStatus.coordinator.version}` : undefined}
                />
                <StatCard
                  icon={Radio}
                  label={t('system.zigbeeAddress', 'Address')}
                  value={zigbeeStatus.coordinator.ieee}
                  subValue={
                    zigbeeStatus.network
                      ? `${t('settings.zigbee.channel')} ${zigbeeStatus.network.channel} · PAN ${zigbeeStatus.network.pan_id}`
                      : undefined
                  }
                />
              </>
            )}
          </div>
        </Section>
      )}

      <Section title={t('system.preview.title')} icon={Activity}>
        <p className={systemInfo.preview?.state === 'ready' ? 'text-bambu-green' : 'text-yellow-400'}>
          {t(`system.preview.states.${systemInfo.preview?.state ?? 'unavailable'}`)}
        </p>
        {systemInfo.preview?.reason && (
          <p className="text-sm text-bambu-gray mt-2">{t(`system.preview.reasons.${systemInfo.preview.reason}`)}</p>
        )}
        <p className="text-sm text-bambu-gray mt-2">{t('system.preview.scope')}</p>
        {systemInfo.preview?.state !== 'ready' && (
          <>
            <p className="text-sm text-bambu-gray mt-2">
              {t(systemInfo.preview?.recovery_required ? 'system.preview.manualRecovery' : 'system.preview.checkLogs')}
            </p>
            {systemInfo.preview?.error_type && (
              <p className="text-sm mt-2">{t('system.preview.error')}: <code>{systemInfo.preview.error_type}</code></p>
            )}
            {systemInfo.preview?.runtime_dir && (
              <p className="text-sm mt-2 break-all">{t('system.preview.directory')}: <code>{systemInfo.preview.runtime_dir}</code></p>
            )}
            <a
              href={`https://docs.bamdude.top/${i18n.resolvedLanguage?.startsWith('uk') ? 'uk/' : ''}reference/troubleshooting/#local-preview-service`}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-block mt-2 text-bambu-green hover:underline"
            >
              {t('system.preview.guide')}
            </a>
          </>
        )}
        {systemInfo.step_preview && <StepPreviewComponentRow state={systemInfo.step_preview} />}
      </Section>

      <Section title={t('system.cameraWorker.title')} icon={Activity}>
        <p className={systemInfo.camera_worker?.state === 'ready' ? 'text-bambu-green' : 'text-yellow-400'}>
          {t(`system.cameraWorker.states.${systemInfo.camera_worker?.state ?? 'unavailable'}`)}
        </p>
        <p className="text-sm text-bambu-gray mt-2">{t('system.cameraWorker.scope')}</p>
        {systemInfo.camera_worker?.reason && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.cameraWorker.reason')}: <code>{systemInfo.camera_worker.reason}</code>
          </p>
        )}
        {systemInfo.camera_worker?.next_retry_at && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.cameraWorker.nextRetry')}: {new Date(systemInfo.camera_worker.next_retry_at).toLocaleTimeString()}
          </p>
        )}
        {systemInfo.camera_worker?.restart_count !== undefined && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.cameraWorker.restarts')}: {systemInfo.camera_worker.restart_count}
          </p>
        )}
      </Section>

      <Section title={t('system.workerBroker.title')} icon={Activity}>
        <p className={systemInfo.worker_broker?.state === 'ready' ? 'text-bambu-green' : 'text-yellow-400'}>
          {t(`system.workerBroker.states.${systemInfo.worker_broker?.state ?? 'unavailable'}`)}
        </p>
        <p className="text-sm text-bambu-gray mt-2">{t('system.workerBroker.scope')}</p>
        {systemInfo.worker_broker?.reason && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.workerBroker.reason')}: <code>{systemInfo.worker_broker.reason}</code>
          </p>
        )}
        {systemInfo.worker_broker?.restarts !== undefined && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.workerBroker.restarts')}: {systemInfo.worker_broker.restarts}
          </p>
        )}
        {systemInfo.worker_broker?.reason === 'restarting' && systemInfo.worker_broker.next_attempt_at && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.workerBroker.nextAttempt')}: {new Date(systemInfo.worker_broker.next_attempt_at).toLocaleTimeString()}
          </p>
        )}
        {systemInfo.worker_broker?.reason === 'restart_paused' && systemInfo.worker_broker.until && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.workerBroker.pausedUntil')}: {new Date(systemInfo.worker_broker.until).toLocaleTimeString()}
          </p>
        )}
        {systemInfo.worker_broker?.reason === 'restart_blocked' && (
          <p className="text-sm text-yellow-400 mt-2">{t('system.workerBroker.blockedBroker')}</p>
        )}
        {(systemInfo.worker_broker?.blocked?.length ?? 0) > 0 && (
          <p className="text-sm text-yellow-400 mt-2">
            {t('system.workerBroker.blocked')}:{' '}
            {systemInfo.worker_broker!.blocked!.map((name, index) => (
              <span key={name}>
                {index > 0 && ', '}
                <code>{name}</code>
              </span>
            ))}
          </p>
        )}
      </Section>

      <Section title={t('system.analysisWorker.title')} icon={Activity}>
        <p className={systemInfo.analysis_worker?.state === 'ready' ? 'text-bambu-green' : 'text-yellow-400'}>
          {t(`system.analysisWorker.states.${systemInfo.analysis_worker?.state ?? 'unavailable'}`)}
        </p>
        <p className="text-sm text-bambu-gray mt-2">{t('system.analysisWorker.scope')}</p>
        {systemInfo.analysis_worker?.reason && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.analysisWorker.reason')}: <code>{systemInfo.analysis_worker.reason}</code>
          </p>
        )}
      </Section>

      <Section title={t('system.assemblyWorker.title')} icon={Activity}>
        <p className={systemInfo.assembly_worker?.state === 'ready' ? 'text-bambu-green' : 'text-yellow-400'}>
          {t(`system.assemblyWorker.states.${systemInfo.assembly_worker?.state ?? 'unavailable'}`)}
        </p>
        <p className="text-sm text-bambu-gray mt-2">{t('system.assemblyWorker.scope')}</p>
        {systemInfo.assembly_worker?.reason && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.assemblyWorker.reason')}: <code>{systemInfo.assembly_worker.reason}</code>
          </p>
        )}
      </Section>

      <Section title={t('system.libraryFileWorker.title')} icon={Activity}>
        <p className={systemInfo.library_file_worker?.state === 'ready' ? 'text-bambu-green' : 'text-yellow-400'}>
          {t(`system.libraryFileWorker.states.${systemInfo.library_file_worker?.state ?? 'unavailable'}`)}
        </p>
        <p className="text-sm text-bambu-gray mt-2">{t('system.libraryFileWorker.scope')}</p>
        {systemInfo.library_file_worker?.reason && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.libraryFileWorker.reason')}: <code>{systemInfo.library_file_worker.reason}</code>
          </p>
        )}
      </Section>

      <Section title={t('system.partRenderWorker.title')} icon={Activity}>
        <p className={systemInfo.part_render_worker?.state === 'ready' ? 'text-bambu-green' : 'text-yellow-400'}>
          {t(`system.partRenderWorker.states.${systemInfo.part_render_worker?.state ?? 'unavailable'}`)}
        </p>
        {systemInfo.part_render_worker?.reason &&
          t(`system.partRenderWorker.reasons.${systemInfo.part_render_worker.reason}`, { defaultValue: '' }) && (
            <p className="text-sm text-bambu-gray mt-2">
              {t(`system.partRenderWorker.reasons.${systemInfo.part_render_worker.reason}`)}
            </p>
          )}
        <p className="text-sm text-bambu-gray mt-2">{t('system.partRenderWorker.scope')}</p>
        {systemInfo.part_render_worker?.reason && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.partRenderWorker.reason')}: <code>{systemInfo.part_render_worker.reason}</code>
          </p>
        )}
        {systemInfo.part_render_worker?.runtime && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.partRenderWorker.runtime', {
              version: systemInfo.part_render_worker.runtime.version,
              pinnedAt: systemInfo.part_render_worker.runtime.pinned_at ?? '–',
            })}
          </p>
        )}
        {systemInfo.part_render_worker?.queue && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.partRenderWorker.queue', {
              pending: systemInfo.part_render_worker.queue.pending,
              failed: systemInfo.part_render_worker.queue.failed,
            })}
          </p>
        )}
        {systemInfo.part_render_worker?.last && (
          <p className="text-sm text-bambu-gray mt-2">
            {t('system.partRenderWorker.last', {
              outcome: t(`system.partRenderWorker.outcomes.${systemInfo.part_render_worker.last.outcome}`, {
                defaultValue: systemInfo.part_render_worker.last.outcome,
              }),
              seconds: (systemInfo.part_render_worker.last.elapsed_ms / 1000).toFixed(1),
            })}
          </p>
        )}
        {systemInfo.part_render_worker?.state !== 'ready' && (
          <a
            href={`https://docs.bamdude.top/${i18n.resolvedLanguage?.startsWith('uk') ? 'uk/' : ''}reference/troubleshooting/#part-thumbnail-worker`}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-block mt-2 text-bambu-green hover:underline"
          >
            {t('system.partRenderWorker.guide')}
          </a>
        )}
      </Section>

      <Section title={t('system.database', 'Database')} icon={Database}>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
          <StatCard
            icon={Database}
            label={t('system.databaseEngine', 'Database Engine')}
            value={systemInfo.database.engine}
            subValue={systemInfo.database.version ? `v${systemInfo.database.version}` : undefined}
          />
        </div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-4">
          <StatCard
            icon={Archive}
            label={t('system.totalArchives', 'Total Archives')}
            value={systemInfo.database.archives}
          />
          <StatCard
            icon={CheckCircle2}
            label={t('system.completed', 'Completed')}
            value={systemInfo.database.archives_completed}
            color="text-green-500"
          />
          <StatCard
            icon={XCircle}
            label={t('system.failed', 'Failed')}
            value={systemInfo.database.archives_failed}
            color="text-red-500"
          />
          <StatCard
            icon={Loader2}
            label={t('system.printing', 'Printing')}
            value={systemInfo.database.archives_printing}
            color="text-yellow-500"
          />
        </div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <StatCard
            icon={Printer}
            label={t('system.printers', 'Printers')}
            value={systemInfo.database.printers}
          />
          <StatCard
            icon={Palette}
            label={t('system.filaments', 'Filaments')}
            value={systemInfo.database.filaments}
          />
          <StatCard
            icon={FolderKanban}
            label={t('system.projects', 'Projects')}
            value={systemInfo.database.projects}
          />
          <StatCard
            icon={Plug}
            label={t('system.smartPlugs', 'Smart Plugs')}
            value={systemInfo.database.smart_plugs}
          />
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-4">
          <StatCard
            icon={Clock}
            label={t('system.totalPrintTime', 'Total Print Time')}
            value={systemInfo.database.total_print_time_formatted}
          />
          <StatCard
            icon={Archive}
            label={t('system.totalFilament', 'Total Filament Used')}
            value={`${systemInfo.database.total_filament_kg} kg`}
            subValue={`${systemInfo.database.total_filament_grams.toLocaleString()} g`}
          />
        </div>
      </Section>

      {/* Database health — engine, mode, pool and the slowest statements.
          This is also the first UI for GET /system/db-pool, which has existed
          since #2572 with no client function at all; collect() already carries
          the pool, so it is rendered here rather than fetched twice. */}
      {dbHealth && (
        <Section title={t('system.databaseHealth', 'Database health')} icon={Activity}>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
            <StatCard
              icon={Database}
              label={t('system.databaseEngine', 'Database Engine')}
              value={dbHealth.version ? `${dbHealth.engine} ${dbHealth.version}` : dbHealth.engine}
              subValue={t(`system.dbMode.${dbHealth.mode}`, dbHealth.mode)}
            />
            {dbHealth.size_bytes !== null && (
              <StatCard
                icon={HardDrive}
                label={t('system.databaseSize', 'Database size')}
                value={formatBytes(dbHealth.size_bytes)}
              />
            )}
            {dbHealth.pool && (
              <StatCard
                icon={Plug}
                label={t('system.connectionPool', 'Connection pool')}
                value={`${dbHealth.pool.checked_out ?? 0} / ${dbHealth.pool.current_size ?? 0}`}
                subValue={t('system.poolOverflow', '{{n}} overflow', { n: dbHealth.pool.overflow ?? 0 })}
              />
            )}
            {dbHealth.postgres && (
              <StatCard
                icon={Activity}
                label={t('system.cacheHitRatio', 'Cache hit ratio')}
                value={
                  dbHealth.postgres.cache_hit_ratio === null
                    ? '–'
                    : `${(dbHealth.postgres.cache_hit_ratio * 100).toFixed(1)}%`
                }
                subValue={t('system.deadlocks', '{{n}} deadlocks', { n: dbHealth.postgres.deadlocks })}
                color={
                  dbHealth.postgres.cache_hit_ratio !== null && dbHealth.postgres.cache_hit_ratio < 0.9
                    ? 'text-yellow-500'
                    : 'text-bambu-green'
                }
              />
            )}
            {dbHealth.sqlite && (
              <StatCard
                icon={Activity}
                label={t('system.journalMode', 'Journal mode')}
                value={dbHealth.sqlite.journal_mode ?? '–'}
                subValue={t('system.walSize', 'WAL {{size}}', {
                  size: formatBytes(dbHealth.sqlite.wal_bytes ?? 0),
                })}
              />
            )}
          </div>

          <div className="mt-4">
            <h3 className="text-sm font-medium text-bambu-gray mb-2">
              {t('system.slowestStatements', 'Slowest statements')}
            </h3>
            {dbHealth.instrumentation.slowest.length > 0 ? (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-bambu-gray text-xs">
                      <th className="text-left font-medium py-1">{t('system.statement', 'Statement')}</th>
                      <th className="text-right font-medium py-1">{t('system.calls', 'Calls')}</th>
                      <th className="text-right font-medium py-1">{t('system.totalMs', 'Total')}</th>
                      <th className="text-right font-medium py-1">{t('system.meanMs', 'Mean')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dbHealth.instrumentation.slowest.map((row, i) => (
                      <tr key={i} className="border-t border-bambu-dark-tertiary">
                        <td className="py-1 pr-3 font-mono text-xs text-white break-all">{row.statement}</td>
                        <td className="py-1 text-right text-bambu-gray tabular-nums">{row.count}</td>
                        <td className="py-1 text-right text-bambu-gray tabular-nums">{Math.round(row.total_ms)} ms</td>
                        <td className="py-1 text-right text-bambu-gray tabular-nums">{Math.round(row.mean_ms)} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              /* Never an empty table on its own: that would read as "no slow
                 queries" rather than "nobody was counting". */
              <p className="text-sm text-bambu-gray">
                {dbHealth.instrumentation.reason ?? t('system.noSlowStatements', 'Nothing over the threshold yet.')}
              </p>
            )}
          </div>

          {/* What PostgreSQL itself knows about where its space went — the
              same question pgAdmin answers. Absent on SQLite, where the file
              IS the database and the storage breakdown already covers it. */}
          {dbHealth.largest_tables && dbHealth.largest_tables.length > 0 && (
            <div className="mt-4">
              <h3 className="text-sm font-medium text-bambu-gray mb-2">
                {t('system.largestTables', 'Largest tables')}
              </h3>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-bambu-gray text-xs">
                      <th className="text-left font-medium py-1">{t('system.table', 'Table')}</th>
                      <th className="text-right font-medium py-1">{t('system.tableSize', 'Size')}</th>
                      <th className="text-right font-medium py-1">{t('system.tableRows', 'Rows')}</th>
                      <th className="text-right font-medium py-1">{t('system.tableScans', 'Seq / index scans')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dbHealth.largest_tables.map((row) => {
                      const scan = dbHealth.scans?.find((s) => s.table === row.table);
                      return (
                        <tr key={row.table} className="border-t border-bambu-dark-tertiary">
                          <td className="py-1 pr-3 font-mono text-xs text-white">{row.table}</td>
                          <td className="py-1 text-right text-bambu-gray tabular-nums">{formatBytes(row.bytes)}</td>
                          <td className="py-1 text-right text-bambu-gray tabular-nums">
                            {row.rows.toLocaleString()}
                          </td>
                          <td className="py-1 text-right text-bambu-gray tabular-nums">
                            {scan ? `${scan.seq_scan.toLocaleString()} / ${scan.idx_scan.toLocaleString()}` : '–'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="mt-1 text-xs text-bambu-gray">
                {t(
                  'system.tableScansHint',
                  'A large table read mostly by sequential scans is the shape that wants an index.',
                )}
              </p>
            </div>
          )}

          {dbHealth.probes_failed.length > 0 && (
            <p className="mt-3 text-xs text-bambu-gray">
              {t('system.probesFailed', 'Could not read: {{list}}', {
                list: dbHealth.probes_failed.join(', '),
              })}
            </p>
          )}
        </Section>
      )}

      {/* Connected Printers */}
      <Section title={t('system.connectedPrinters', 'Connected Printers')} icon={Printer}>
        <div className="flex items-center gap-4 mb-4">
          <div className="text-3xl font-bold text-bambu-green">
            {systemInfo.printers.connected}
          </div>
          <div className="text-bambu-gray">
            {t('system.ofTotal', 'of {{total}} printers connected', {
              total: systemInfo.printers.total,
            })}
          </div>
        </div>
        {systemInfo.printers.connected_list.length > 0 ? (
          <div className="space-y-2">
            {systemInfo.printers.connected_list.map((printer) => (
              <div
                key={printer.id}
                className="flex items-center justify-between p-3 bg-bambu-dark rounded-lg"
              >
                <div className="flex items-center gap-3">
                  <div className="w-2 h-2 rounded-full bg-bambu-green" />
                  <span className="font-medium text-white">{printer.name}</span>
                </div>
                <div className="flex items-center gap-4 text-sm text-bambu-gray">
                  <span>{printer.model}</span>
                  <span
                    className={`px-2 py-0.5 rounded ${
                      printer.state === 'RUNNING'
                        ? 'bg-bambu-green/20 text-bambu-green'
                        : printer.state === 'IDLE'
                        ? 'bg-blue-100 text-blue-700 dark:bg-blue-500/20 dark:text-blue-400'
                        : 'bg-bambu-dark-tertiary'
                    }`}
                  >
                    {printer.state}
                  </span>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <p className="text-bambu-gray">{t('system.noPrintersConnected', 'No printers connected')}</p>
        )}
      </Section>

      {/* Storage */}
      <Section title={t('system.storage', 'Storage')} icon={HardDrive}>
        <div className="space-y-4">
          <div>
            <div className="flex justify-between text-sm mb-1">
              <span className="text-bambu-gray">{t('system.diskUsage', 'Disk Usage')}</span>
              <span className="text-white">
                {systemInfo.storage.disk_used_formatted} / {systemInfo.storage.disk_total_formatted}
              </span>
            </div>
            <ProgressBar percent={systemInfo.storage.disk_percent_used} color={diskColor} />
            <p className="text-xs text-bambu-gray mt-1">
              {systemInfo.storage.disk_free_formatted} {t('system.free', 'free')} (
              {(100 - systemInfo.storage.disk_percent_used).toFixed(1)}%)
            </p>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <StatCard
              icon={Archive}
              label={t('system.archiveStorage', 'Archive Storage')}
              value={systemInfo.storage.archive_size_formatted}
            />
            <StatCard
              icon={Database}
              label={t('system.databaseSize', 'Database Size')}
              value={systemInfo.storage.database_size_formatted}
            />
            {libraryStats && (
              <StatCard
                icon={FolderOpen}
                label={t('system.fileManagerStorage', 'File Manager')}
                value={formatBytes(libraryStats.total_size_bytes)}
                subValue={`${libraryStats.total_files} files, ${libraryStats.total_folders} folders`}
              />
            )}
          </div>
        </div>
      </Section>

      {/* System Resources */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {/* Memory */}
        <Section title={t('system.memory', 'Memory')} icon={MemoryStick}>
          <div className="space-y-4">
            <div>
              <div className="flex justify-between text-sm mb-1">
                <span className="text-bambu-gray">{t('system.memoryUsage', 'Memory Usage')}</span>
                <span className="text-white">
                  {systemInfo.memory.used_formatted} / {systemInfo.memory.total_formatted}
                </span>
              </div>
              <ProgressBar percent={systemInfo.memory.percent_used} color={memoryColor} />
              <p className="text-xs text-bambu-gray mt-1">
                {systemInfo.memory.available_formatted} {t('system.available', 'available')}
              </p>
            </div>
          </div>
        </Section>

        {/* CPU */}
        <Section title={t('system.cpu', 'CPU')} icon={Cpu}>
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-4">
              <StatCard
                icon={Cpu}
                label={t('system.cores', 'Cores')}
                value={systemInfo.cpu.count}
                subValue={`${systemInfo.cpu.count_logical} logical`}
              />
              <StatCard
                icon={Cpu}
                label={t('system.usage', 'Usage')}
                value={`${systemInfo.cpu.percent}%`}
              />
            </div>
          </div>
        </Section>
      </div>

      {/* System Details */}
      <Section title={t('system.systemDetails', 'System Details')} icon={Server}>
        <div className="grid grid-cols-2 md:grid-cols-3 gap-4">
          <StatCard
            icon={Server}
            label={t('system.os', 'Operating System')}
            value={systemInfo.system.platform}
            subValue={systemInfo.system.platform_release}
          />
          <StatCard
            icon={Cpu}
            label={t('system.architecture', 'Architecture')}
            value={systemInfo.system.architecture}
          />
          <StatCard
            icon={Server}
            label={t('system.python', 'Python')}
            value={systemInfo.system.python_version}
          />
          <StatCard
            icon={Clock}
            label={t('system.systemUptime', 'System Uptime')}
            value={systemInfo.system.uptime_formatted}
          />
          <StatCard
            icon={Clock}
            label={t('system.systemStarted', 'System Started')}
            value={formatDateTime(systemInfo.system.boot_time, timeFormat)}
          />
          <StatCard
            icon={Server}
            label={t('system.hostname', 'Hostname')}
            value={systemInfo.system.hostname}
          />
        </div>
      </Section>

      {diagnosticPrinter && (
        <ConnectionDiagnosticModal
          printerId={diagnosticPrinter.id}
          printerName={diagnosticPrinter.name}
          onClose={() => setDiagnosticPrinter(null)}
        />
      )}
    </div>
  );
}
