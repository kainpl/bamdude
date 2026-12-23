import { useId, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Info, RefreshCw } from 'lucide-react';
import { api, supportApi } from '../api/client';
import { Button } from '../components/Button';
import { LoadingBlock } from '../components/LoadingBlock';
import { PrintStateIssuesPanel } from '../components/PrintStateIssuesPanel';
import { QueueLeftoversPanel } from '../components/QueueLeftoversPanel';
import { attention as findAttention, type Read } from '../components/system-info/attention';
import { DataTab } from '../components/system-info/DataTab';
import { OverviewTab } from '../components/system-info/OverviewTab';
import { PrintersTable } from '../components/system-info/PrintersTable';
import {
  INFO_SECTIONS, PRINT_STATE_ANCHOR, sectionFromAddress, type InfoSection,
} from '../components/system-info/sections';
import { ServicesTab } from '../components/system-info/ServicesTab';
import { SupportBundleNotice } from '../components/system-info/SupportBundleNotice';
import { SupportTab } from '../components/system-info/SupportTab';
import { useAnchorScroll } from '../components/system-info/useAnchorScroll';
import { useSupportBundle } from '../components/system-info/useSupportBundle';
import { WorkshopTabPanel, WorkshopTabs } from '../components/workshop/WorkshopTabs';
import { useAuth } from '../contexts/AuthContext';
import { useSectionScrollMemory } from '../hooks/useSectionScrollMemory';
import { useSlicerHealth } from '../hooks/useSlicerHealth';
import type { TimeFormat } from '../utils/date';

const HEALTH_POLL_MS = 5 * 60_000;
/** After a repair the server still answers with its background check's last count, so it is asked more often. */
const AFTER_REPAIR_POLL_MS = 30_000;
const AFTER_REPAIR_MS = 5 * 60_000;

/** The figures of every tab, which Refresh reads again; the blocks with a button of their own keep it. `exact` – other screens keep longer keys that begin the same. */
const REFRESHED = [
  ['systemInfo'], ['system-database'], ['library-stats'], ['printers'], ['zigbee-status'], ['zigbee-devices'],
  ['slicerHealth', 'orcaslicer'], ['slicerHealth', 'bambu_studio'], ['systemHealth'],
];

/** Where an address points inside its tab: the row first, the block that holds it as the fallback. */
function anchorTargets(search: string, hash: string): string[] {
  let anchor: string;
  try {
    anchor = decodeURIComponent(hash.replace(/^#/, ''));
  } catch {
    return []; // Not an address of ours.
  }
  if (!anchor) return [];
  if (!anchor.startsWith(PRINT_STATE_ANCHOR)) return [anchor];
  const params = new URLSearchParams(search);
  const row = [params.get('printer_id'), params.get('kind'), params.get('target_id')];
  const named = anchor !== PRINT_STATE_ANCHOR
    ? [anchor]
    : row.every(Boolean) ? [`${PRINT_STATE_ANCHOR}-${row.join('-')}`] : [];
  return [...named, PRINT_STATE_ANCHOR];
}

/**
 * The Information page: five tabs over one set of reads. The reads live here and not in the tabs, because
 * «Needs attention» and the strip's counts are made of all of them whichever tab is open. Each read asks
 * only what the person may see – a permanent 403 would otherwise read as «could not be checked».
 */
export function SystemInfoPage() {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { hasPermission, hasAnyPermission } = useAuth();
  const canReadPrinters = hasPermission('printers:read');
  const canReadZigbee = hasPermission('smart_plugs:read');
  const canReadLibrary = hasPermission('library:read');
  const canReadLibraryStats = hasAnyPermission('library:read_all', 'library:read_own');
  const canReadLogs = hasPermission('settings:read');

  const systemInfo = useQuery({ queryKey: ['systemInfo'], queryFn: api.getSystemInfo, refetchInterval: 30_000 });
  // ⚠️ Slower than /system/info on purpose: this one is dialect-branched and heavier, and its numbers do not
  // move between two 30-second ticks.
  const dbHealth = useQuery({ queryKey: ['system-database'], queryFn: api.getDatabaseHealth, refetchInterval: 60_000 });
  const settings = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  const libraryStats = useQuery({
    queryKey: ['library-stats'], queryFn: api.getLibraryStats, enabled: canReadLibraryStats,
  });
  const printers = useQuery({ queryKey: ['printers'], queryFn: api.getPrinters, enabled: canReadPrinters });
  const zigbee = useQuery({
    queryKey: ['zigbee-status'], queryFn: api.getZigbeeStatus, enabled: canReadZigbee, refetchInterval: 30_000,
  });
  const zigbeeDevices = useQuery({
    queryKey: ['zigbee-devices'], queryFn: api.getZigbeeDevices, enabled: canReadZigbee, refetchInterval: 30_000,
  });
  const slicing = settings.data?.use_slicer_api;
  const orcaslicer = useSlicerHealth('orcaslicer', 30_000, canReadLibrary && slicing === true);
  const bambuStudio = useSlicerHealth('bambu_studio', 30_000, canReadLibrary && slicing === true);
  const [repairedAt, setRepairedAt] = useState<number | null>(null);
  const health = useQuery({
    queryKey: ['systemHealth'],
    queryFn: api.getSystemHealth,
    staleTime: 60_000,
    refetchInterval: () =>
      repairedAt !== null && Date.now() - repairedAt < AFTER_REPAIR_MS ? AFTER_REPAIR_POLL_MS : HEALTH_POLL_MS,
  });
  const debug = useQuery({
    queryKey: ['debugLogging'], queryFn: supportApi.getDebugLoggingState, enabled: canReadLogs,
    staleTime: 10_000, refetchInterval: 10_000,
  });
  const bundle = useSupportBundle(canReadLogs);

  const [debugToggling, setDebugToggling] = useState(false);
  const toggleDebug = async () => {
    setDebugToggling(true);
    try {
      // The answer carries a fresh `enabled_at`, so it goes into the cache as it is.
      queryClient.setQueryData(['debugLogging'], await supportApi.setDebugLogging(!debug.data?.enabled));
    } catch (err) {
      console.error('Failed to toggle debug logging:', err);
    } finally {
      setDebugToggling(false);
    }
  };

  const [refreshing, setRefreshing] = useState(false);
  const refresh = async () => {
    setRefreshing(true);
    await Promise.all(REFRESHED.map((queryKey) => queryClient.refetchQueries({ queryKey, exact: true, type: 'active' })));
    setRefreshing(false);
  };

  const read = <T,>(allowed: boolean, query: { data: T | undefined; isError: boolean }): Read<T> =>
    allowed ? { data: query.data, failed: query.isError } : null;
  const attention = findAttention({
    info: read(true, systemInfo),
    health: read(true, health),
    zigbee: read(canReadZigbee, zigbee),
    settings: read(canReadLibrary, settings),
    slicers: canReadLibrary ? [read(true, orcaslicer), read(true, bambuStudio)] : null,
    database: read(true, dbHealth),
    printers: read(canReadPrinters, printers),
    library: read(canReadLibraryStats, libraryStats),
    zigbeeDevices: read(canReadZigbee, zigbeeDevices),
  });

  const section = sectionFromAddress(location.search, location.hash);
  // The anchor goes with a change of tab – it would hold the page on its own one. The discrepancy's
  // address stays: its panel lives on, hidden, and would otherwise read an empty one.
  const open = (next: InfoSection, replace: boolean) => {
    const params = new URLSearchParams(location.search);
    if (next === 'overview') params.delete('tab');
    else params.set('tab', next);
    navigate({ search: params.toString(), hash: '' }, { replace });
  };
  const jump = (next: InfoSection) => open(next, false);

  const idBase = useId();
  const page = useRef<HTMLDivElement>(null);
  const strip = useRef<HTMLDivElement>(null);
  const [visited, setVisited] = useState<ReadonlySet<InfoSection>>(() => new Set([section]));
  if (!visited.has(section)) setVisited(new Set([...visited, section]));
  useSectionScrollMemory(section, strip);
  // After the memory above: an address that names a block is stronger than the place the tab was left at.
  useAnchorScroll({
    address: `${location.key}${location.search}${location.hash}`,
    targets: anchorTargets(location.search, location.hash),
    container: page,
  });

  const info = systemInfo.data;
  const timeFormat: TimeFormat = settings.data?.time_format || 'system';
  const params = new URLSearchParams(location.search);
  // Only what the panel reads: a change of `tab` must not empty its filter, its history and its open dialog.
  const issueKey = ['printer_id', 'kind', 'target_id'].map((name) => params.get(name) ?? '').join('|');
  /** For the tabs made of the system figures: the wait or the failure, in their place. */
  const missing = info ? null : systemInfo.isLoading
    ? <LoadingBlock label={t('common.loading')} className="h-32 text-bambu-gray" />
    : <p role="alert" className="py-4 text-center text-bambu-gray">{t('system.failedToLoad')}</p>;

  function body(value: InfoSection) {
    switch (value) {
      case 'overview':
        return (
          <>
            <OverviewTab attention={attention} info={info} printers={printers.data} timeFormat={timeFormat} onOpen={jump} />
            {missing}
          </>
        );
      case 'services':
        return (
          <>
            {missing}
            <ServicesTab
              info={info}
              slicers={canReadLibrary ? { enabled: slicing, orcaslicer, bambuStudio } : null}
              zigbee={zigbee.data}
              zigbeeDevices={zigbeeDevices.data?.devices}
            />
          </>
        );
      case 'printers':
        return (
          <div className="space-y-4">
            <PrintersTable
              info={info}
              printers={printers.data}
              canDiagnose={canReadPrinters}
              loading={systemInfo.isLoading || printers.isLoading}
              failed={canReadPrinters ? printers.isError : systemInfo.isError}
            />
            <PrintStateIssuesPanel
              key={issueKey}
              search={location.search}
              onRepaired={() => {
                setRepairedAt(Date.now());
                void health.refetch();
              }}
            />
            <QueueLeftoversPanel />
          </div>
        );
      case 'data':
        return (
          <>
            {missing}
            <DataTab info={info} dbHealth={dbHealth.data} dbFailed={dbHealth.isError} libraryStats={libraryStats.data} />
          </>
        );
      case 'support':
        return (
          <SupportTab
            visible={section === 'support'}
            health={health}
            canReadLogs={canReadLogs}
            debug={debug.data}
            onToggleDebug={() => void toggleDebug()}
            toggling={debugToggling}
            canUpdate={hasPermission('settings:update')}
            bundle={bundle}
            // The printer row carries what the operator switched on, which is the question here.
            recordingPrinters={(printers.data ?? []).filter((printer) => printer.mqtt_recording)}
          />
        );
    }
  }

  return (
    <div ref={page} className="space-y-4 p-4 text-sm">
      {/* Drawn before the numbers arrive, and when they never do: the page names itself and Refresh is there to
          press. Stacked on a phone; `items-start` keeps the button at its own width. */}
      <div className="flex flex-col items-start gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="flex items-center gap-3 text-2xl font-bold text-white"><Info className="h-6 w-6 text-bambu-green" />{t('system.title')}</h1>
          <p className="text-bambu-gray">{t('system.subtitle')}</p>
        </div>
        <Button variant="secondary" size="sm" onClick={() => void refresh()} disabled={refreshing}>
          <RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} />
          {t('common.refresh')}
        </Button>
      </div>

      {/* At least a screen tall under the header, like the product page: a tab that is still loading must not
          shorten the document and move the strip. */}
      <div className="min-h-[calc(100dvh-var(--app-top,0px))]">
        <div ref={strip}>
          <WorkshopTabs
            idBase={idBase}
            ariaLabel={t('system.tabs.label')}
            value={section}
            items={INFO_SECTIONS.map((value) => ({
              value,
              label: (
                <>
                  {t(`system.tabs.${value}`)}
                  {attention.counts[value] > 0 && (
                    <>
                      <span aria-hidden="true" className="ml-1.5 inline-block min-w-5 rounded-full bg-amber-100 px-1.5 text-center text-xs font-medium text-amber-800 tabular-nums dark:bg-amber-500/20 dark:text-amber-300">
                        {attention.counts[value]}
                      </span>
                      <span className="sr-only">, {t('system.tabs.problems', { count: attention.counts[value] })}</span>
                    </>
                  )}
                </>
              ),
            }))}
            onChange={(next) => open(next, true)}
            size="detail"
            panels="all"
          />
        </div>
        {section !== 'support' && canReadLogs && <SupportBundleNotice bundle={bundle} onOpen={() => jump('support')} />}
        {INFO_SECTIONS.map((value) => (
          <WorkshopTabPanel key={value} idBase={idBase} value={value} hidden={value !== section} className="pt-4">
            {visited.has(value) && body(value)}
          </WorkshopTabPanel>
        ))}
      </div>
    </div>
  );
}
