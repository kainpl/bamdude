import type { UseQueryResult } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { DebugLoggingState, Printer, SystemHealthResult } from '../../api/client';
import { Button } from '../Button';
import { DownloadJobPanel } from '../downloads/DownloadJobPanel';
import { LoadingBlock } from '../LoadingBlock';
import { LogArchivesPanel } from '../LogArchivesPanel';
import { LogViewer } from '../LogViewer';
import { SystemHealthPanel } from '../SystemHealthPanel';
import { Disclosure, InfoCard, StateDot } from './parts';
import type { SupportBundle } from './useSupportBundle';

const COLLECTED = Array.from({ length: 12 }, (_, i) => `support.collectItem${i + 1}`);
const NOT_COLLECTED = Array.from({ length: 7 }, (_, i) => `support.notItem${i + 1}`);

function Step({ n, title, action, children }: { n: number; title: string; action?: ReactNode; children?: ReactNode }) {
  return (
    <li className="flex gap-3 py-2 first:pt-0 last:pb-0">
      <span aria-hidden="true" className="w-4 shrink-0 pt-1 text-bambu-gray tabular-nums">{n}.</span>
      <div className="min-w-0 flex-1 space-y-2">
        <div className="flex min-h-7 flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <span className="text-white">{title}</span>
          {action}
        </div>
        {children}
      </div>
    </li>
  );
}

function ReportCard({ debug, onToggleDebug, toggling, canUpdate, bundle, recordingPrinters }: {
  debug: DebugLoggingState | undefined;
  onToggleDebug: () => void;
  toggling: boolean;
  canUpdate: boolean;
  bundle: SupportBundle;
  recordingPrinters: Printer[];
}) {
  const { t } = useTranslation();
  const enabled = Boolean(debug?.enabled);
  const { job } = bundle;
  return (
    <InfoCard title={t('support.reportTitle')}>
      <p className="mb-3 text-xs text-bambu-gray">{t('support.description')}</p>
      <ol className="divide-y divide-bambu-dark-tertiary">
        <Step
          n={1}
          title={t('support.step1')}
          action={canUpdate && (
            <Button variant={enabled ? 'secondary' : 'primary'} size="sm" onClick={onToggleDebug} disabled={toggling}>
              {toggling && <Loader2 className="h-4 w-4 animate-spin" />}
              {enabled ? t('support.disableDebug') : t('support.enableDebug')}
            </Button>
          )}
        >
          <p className="text-xs text-bambu-gray">
            <StateDot tone={enabled ? 'warn' : 'idle'}>
              {t('support.debugLogging')}: {enabled ? t('support.debugLoggingEnabled') : t('support.debugLoggingDisabled')}
              {debug?.enabled && debug.duration_seconds !== null && (
                <span className="text-amber-700 dark:text-amber-400">
                  {' '}({t('units.minutesSeconds', {
                    minutes: Math.floor(debug.duration_seconds / 60), seconds: Math.floor(debug.duration_seconds % 60),
                  })})
                </span>
              )}
            </StateDot>
          </p>
        </Step>
        <Step n={2} title={t('support.step2')} />
        <Step
          n={3}
          title={t('support.step3')}
          action={
            <Button
              variant="secondary"
              size="sm"
              onClick={() => void bundle.start()}
              disabled={bundle.building || !enabled}
              data-hint={!enabled ? t('support.enableDebugFirst') : undefined}
            >
              {bundle.building && <Loader2 className="h-4 w-4 animate-spin" />}
              {bundle.building ? t('support.bundleGenerating') : t('common.download')}
            </Button>
          }
        >
          <p className="text-xs text-bambu-gray">{t('support.supportBundleDescription')}</p>
          {/* MQTT recordings, opt-in per printer.
              ⚠️ The label names what it adds. Everything else in this ZIP is sanitised — no names, serials
              or IPs — and the text posted to GitHub says so; a raw capture carries the serial in the topic
              and LAN addresses in net.info. Somebody attaching this to a public issue should know that
              before they tick it, not after. */}
          {recordingPrinters.length > 0 && (
            <div className="space-y-2">
              <p className="text-bambu-gray">{t('support.mqttRecordingsAvailable')}</p>
              {recordingPrinters.map((printer) => (
                <label key={printer.id} className="flex cursor-pointer items-start gap-2 text-white">
                  <input
                    type="checkbox"
                    className="mt-0.5 accent-bambu-green"
                    checked={bundle.recordings.includes(printer.id)}
                    onChange={(e) => {
                      const { checked } = e.target;
                      bundle.setRecordings((prev) => (checked ? [...prev, printer.id] : prev.filter((id) => id !== printer.id)));
                    }}
                  />
                  <span>{t('support.includeMqttRecording', { name: printer.name })}</span>
                </label>
              ))}
            </div>
          )}
          {/* The job: its phase, Cancel while it builds, Save once it is ready. */}
          {job && (
            <DownloadJobPanel
              job={job}
              lost={bundle.lost}
              saving={bundle.saving}
              saveError={bundle.saveError}
              onCancel={() => void bundle.cancel()}
              onSave={(acceptPartial) => void bundle.save(acceptPartial)}
              onDismiss={bundle.dismiss}
              className=""
              failedMessage={job.error === 'nothing_downloaded' ? t('support.bundleNotBuilt') : null}
            />
          )}
          {/* The wait is longer than a file export's (#1506 follow-up): what is running is said. */}
          {bundle.building && (
            <ul className="list-inside list-disc space-y-0.5 text-xs text-bambu-gray">
              <li>{t('support.bundleStepConnection')}</li>
              <li>{t('support.bundleStepVirtualPrinters')}</li>
              <li>{t('support.bundleStepLogScan')}</li>
              <li>{t('support.bundleStepBuild')}</li>
            </ul>
          )}
          {bundle.error && <p role="alert" className="text-red-700 dark:text-red-400">{bundle.error}</p>}
        </Step>
        <Step n={4} title={t('support.step4')} />
      </ol>
      <div className="mt-2 border-t border-bambu-dark-tertiary pt-2">
        <Disclosure open={false} header={<span className="text-white">{t('support.privacyTitle')}</span>}>
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <p className="mb-1 font-medium text-bambu-green">{t('support.collected')}</p>
              <ul className="list-inside list-disc space-y-0.5">{COLLECTED.map((key) => <li key={key}>{t(key)}</li>)}</ul>
            </div>
            <div>
              <p className="mb-1 font-medium text-red-700 dark:text-red-400">{t('support.notCollected')}</p>
              <ul className="list-inside list-disc space-y-0.5">{NOT_COLLECTED.map((key) => <li key={key}>{t(key)}</li>)}</ul>
            </div>
          </div>
          <p className="text-xs">{t('support.privacyNote')}</p>
        </Disclosure>
      </div>
    </InfoCard>
  );
}

/**
 * Known problems first: that scan needs only the page's own right, so the tab is there for everybody. The
 * rest reads the server's logs, which is `settings:read` – without it the blocks could only answer 403.
 */
export function SupportTab({ visible, health, canReadLogs, ...report }: {
  /** The tab is the open one: a hidden log neither polls nor scrolls. */
  visible: boolean;
  health: UseQueryResult<SystemHealthResult>;
  canReadLogs: boolean;
} & Parameters<typeof ReportCard>[0]) {
  const { t } = useTranslation();
  return (
    <div className="space-y-4">
      <InfoCard
        title={t('systemHealth.sectionTitle')}
        aside={
          <Button variant="secondary" size="sm" onClick={() => void health.refetch()} disabled={health.isFetching}>
            {t('systemHealth.rescan')}
          </Button>
        }
      >
        <p className="mb-3 text-xs text-bambu-gray">{t('systemHealth.sectionDescription')}</p>
        {health.data ? (
          <SystemHealthPanel result={health.data} showPrintState />
        ) : health.isError ? (
          <p role="alert" className="text-amber-700 dark:text-amber-400">{t('systemHealth.failed')}</p>
        ) : (
          <LoadingBlock label={t('common.loading')} className="py-4 text-bambu-gray" />
        )}
      </InfoCard>
      {canReadLogs && (
        <>
          <ReportCard {...report} />
          <LogViewer visible={visible} />
          <LogArchivesPanel />
        </>
      )}
    </div>
  );
}
